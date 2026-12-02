# services/auto_publish_service.py
"""Schedules that publish by themselves.

Two ways in, one publisher:

* Publish later (manual): a manager builds a week and picks a date and time; at that time
  the week's drafts are published exactly as "Publish" would.
* Auto-schedule (per location, off unless turned on): every week at the chosen weekday and
  time (store time) next week is published with nobody touching it.
    - next week has no shifts  -> this week's shifts are copied into it with the same people.
      Anyone who can't work a copied shift (time off, overlap, outside availability, left
      the store) is left off and that shift stays open; the managers' summary says who.
    - next week already has shifts -> those are published as they are; nothing is copied.
    - a manager's own "publish later" for that week wins: auto-schedule leaves it alone.

Staff get the usual "Schedule Published" notice; managers get a summary of what happened.
run_due() is called every minute by the Celery beat task (workers/tasks.py); every run is
locked per row, so two workers never publish the same thing twice.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, time, timedelta

from extensions import db
from models import (AutoSchedule, Employment, Location, ScheduledPublish, Shift, ShiftAssignment,
                    ShiftBreak)
from services.notification_service import NotificationService
from services.shift_service import ShiftService
from utils import timezones as tzu
from utils.roles import MANAGER_ROLES
from utils.schedule_rules import check_placement

log = logging.getLogger("proshifts.autopublish")
notif_svc = NotificationService()
shift_svc = ShiftService()

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _fmt_local(dt_utc, tz) -> str:
    d = tzu.as_aware_utc(dt_utc).astimezone(tz)
    return f"{d.strftime('%a %b')} {d.day}, {d.strftime('%I:%M %p').lstrip('0')}"


def _week_label(monday) -> str:
    return f"{monday.strftime('%b')} {monday.day}"


def _plus_week(dt_utc, tz):
    """Same local wall-clock time 7 days later (so a 9 AM shift stays 9 AM across DST)."""
    local = tzu.as_aware_utc(dt_utc).astimezone(tz).replace(tzinfo=None) + timedelta(days=7)
    return tzu.localize(local, tz).astimezone(tzu.UTC)


class AutoPublishService:

    # ── Auto-schedule settings ───────────────────────────────────────────────
    def get_settings(self, *, caller_user_id, location_id):
        ShiftService._assert_manager(caller_user_id, location_id)
        return self._settings_dict(location_id)

    def update_settings(self, *, caller_user_id, location_id, enabled, weekday=None, publish_time=None):
        ShiftService._assert_manager(caller_user_id, location_id)
        row = AutoSchedule.query.get(location_id) or AutoSchedule(location_id=location_id)
        if weekday is not None:
            try:
                weekday = int(weekday)
            except (TypeError, ValueError):
                raise ValueError("weekday must be 0 (Monday) to 6 (Sunday)")
            if not 0 <= weekday <= 6:
                raise ValueError("weekday must be 0 (Monday) to 6 (Sunday)")
        if publish_time is not None and not _HHMM.match(str(publish_time)):
            raise ValueError("time must be HH:MM (24-hour)")
        was = (bool(row.enabled), row.weekday, row.publish_time)
        row.enabled = bool(enabled)
        if weekday is not None:
            row.weekday = weekday
        if publish_time is not None:
            row.publish_time = publish_time
        if row.weekday is None:
            row.weekday = 3
        if not row.publish_time:
            row.publish_time = "17:00"
        if row.enabled and (not was[0] or (row.weekday, row.publish_time) != was[1:]):
            # Counts from now: never fires for a time that already went by.
            row.active_since = tzu.utc_now()
        row.updated_by = caller_user_id
        row.updated_at = datetime.utcnow()
        db.session.add(row)
        db.session.commit()
        return self._settings_dict(location_id)

    def _settings_dict(self, location_id):
        row = AutoSchedule.query.get(location_id)
        tz = tzu.location_tz_by_id(location_id)
        enabled = bool(row and row.enabled)
        weekday = row.weekday if row else 3
        publish_time = row.publish_time if row else "17:00"
        out = {"location_id": location_id, "enabled": enabled, "weekday": weekday,
               "weekday_name": WEEKDAYS[weekday], "time": publish_time, "timezone": str(tz),
               "next_run_at": None, "next_run_label": None, "next_week_start": None}
        if enabled:
            at, target = self._next_run(row, tz)
            out.update(next_run_at=at.isoformat(), next_run_label=_fmt_local(at, tz),
                       next_week_start=target.isoformat())
        last = (ScheduledPublish.query.filter_by(location_id=location_id, source="auto")
                .order_by(ScheduledPublish.publish_at.desc()).first())
        out["last_run"] = self._publish_dict(last, tz) if last else None
        return out

    @staticmethod
    def _run_moment(row, tz, local_day):
        """The run time in the week containing local_day, as aware UTC, and the week it publishes."""
        monday = tzu.week_monday(local_day)
        hh, mm = (int(x) for x in row.publish_time.split(":"))
        run_local = datetime.combine(monday + timedelta(days=row.weekday), time(hh, mm))
        return tzu.localize(run_local, tz).astimezone(tzu.UTC), monday + timedelta(days=7)

    def _next_run(self, row, tz):
        today = tzu.local_today(tz)
        at, target = self._run_moment(row, tz, today)
        since = tzu.as_aware_utc(row.active_since) if row.active_since else None
        if at <= tzu.utc_now() or (since and at < since) or row.last_run_week == target:
            at, target = self._run_moment(row, tz, today + timedelta(days=7))
        return at, target

    # ── Publish later ────────────────────────────────────────────────────────
    def schedule(self, *, caller_user_id, location_id, week_start, publish_at):
        ShiftService._assert_manager(caller_user_id, location_id)
        day = tzu.parse_date(week_start)
        if not day:
            raise ValueError("week_start must be YYYY-MM-DD")
        day = tzu.week_monday(day)
        tz = tzu.location_tz_by_id(location_id)
        try:
            when = datetime.fromisoformat(str(publish_at).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            raise ValueError("publish_at must be a date and time, e.g. 2026-12-03T17:00")
        # A time without an offset is store time (what the manager picked on the store's clock).
        when = tzu.localize(when, tz).astimezone(tzu.UTC)
        if when <= tzu.utc_now() + timedelta(minutes=1):
            raise ValueError("Pick a time in the future")
        ws, we = shift_svc._local_week(location_id, day)
        if not Shift.query.filter(Shift.location_id == location_id, Shift.status == "draft",
                                  Shift.start_time >= ws, Shift.start_time < we).count():
            raise ValueError("No draft shifts found for this week")
        row = (ScheduledPublish.query.filter_by(location_id=location_id, week_start=day, status="pending")
               .with_for_update().first())
        if row:  # one waiting publish per week: picking a new time moves it
            row.publish_at, row.created_by, row.source = when, caller_user_id, "manual"
        else:
            row = ScheduledPublish(location_id=location_id, week_start=day, publish_at=when,
                                   source="manual", status="pending", created_by=caller_user_id)
            db.session.add(row)
        db.session.commit()
        return self._publish_dict(row, tz)

    def list_scheduled(self, *, caller_user_id, location_id):
        ShiftService._assert_manager(caller_user_id, location_id)
        tz = tzu.location_tz_by_id(location_id)
        rows = (ScheduledPublish.query.filter_by(location_id=location_id, status="pending")
                .order_by(ScheduledPublish.publish_at).all())
        return [self._publish_dict(r, tz) for r in rows]

    def cancel(self, *, caller_user_id, publish_id):
        row = ScheduledPublish.query.get(publish_id)
        if not row:
            raise LookupError("Scheduled publish not found")
        ShiftService._assert_manager(caller_user_id, row.location_id)
        if row.status != "pending":
            raise ValueError("This publish already ran")
        row.status, row.finished_at = "cancelled", tzu.utc_now()
        db.session.commit()
        return self._publish_dict(row, tzu.location_tz_by_id(row.location_id))

    @staticmethod
    def _publish_dict(row, tz):
        return {"publish_id": row.publish_id, "location_id": row.location_id,
                "week_start": row.week_start.isoformat(), "publish_at": tzu.as_aware_utc(row.publish_at).isoformat(),
                "publish_at_label": _fmt_local(row.publish_at, tz), "source": row.source,
                "status": row.status, "result": row.result}

    # ── The runner (every minute) ────────────────────────────────────────────
    def run_due(self, now=None):
        """Publishes everything that is due. Returns what ran, for logs and tests."""
        now = now or tzu.utc_now()
        ran = []
        # Manual first, so a manager's own time for a week is what auto-schedule sees.
        for pid in [r.publish_id for r in ScheduledPublish.query.filter(
                ScheduledPublish.status == "pending", ScheduledPublish.publish_at <= now).all()]:
            ran.append(self._run_manual(pid, now))
        for loc_id in [r.location_id for r in AutoSchedule.query.filter_by(enabled=True).all()]:
            out = self._run_auto(loc_id, now)
            if out:
                ran.append(out)
        return [r for r in ran if r]

    def _run_manual(self, publish_id, now):
        row = (ScheduledPublish.query.filter_by(publish_id=publish_id, status="pending")
               .with_for_update(skip_locked=True).first())
        if not row or tzu.as_aware_utc(row.publish_at) > now:
            db.session.rollback()
            return None
        tz = tzu.location_tz_by_id(row.location_id)
        try:
            count = shift_svc.publish_drafts(location_id=row.location_id, day=row.week_start)
        except Exception:  # never leave the row locked and pending forever
            db.session.rollback()
            log.exception("scheduled publish %s failed", publish_id)
            row = ScheduledPublish.query.get(publish_id)
            row.status, row.finished_at = "failed", now
            row.result = {"reason": "Something went wrong while publishing."}
            db.session.commit()
            self._tell_managers(row.location_id, "Scheduled publish failed",
                                f"The schedule for the week of {_week_label(row.week_start)} wasn't published. "
                                "Publish it from the schedule.", row)
            return {"publish_id": publish_id, "status": "failed"}
        row = ScheduledPublish.query.get(publish_id)
        if count:
            row.status, row.result = "done", {"published": count, "copied": 0, "left_off": []}
            body = (f"The schedule for the week of {_week_label(row.week_start)} was published as planned "
                    f"({count} shift{'s' if count != 1 else ''}). Staff have been notified.")
            title = "Schedule published"
        else:
            already = self._week_shifts(row.location_id, row.week_start, tz, status="published")
            row.status = "done" if already else "failed"
            row.result = {"published": 0, "reason": "Already published" if already else "There were no shifts to publish."}
            title = "Schedule published" if already else "Scheduled publish: nothing to publish"
            body = (f"The week of {_week_label(row.week_start)} was already published." if already else
                    f"The week of {_week_label(row.week_start)} had no draft shifts, so nothing was published.")
        row.finished_at = now
        db.session.commit()
        if count or not already:
            self._tell_managers(row.location_id, title, body, row)
        return {"publish_id": publish_id, "status": row.status, "published": count}

    def _run_auto(self, location_id, now):
        settings = (AutoSchedule.query.filter_by(location_id=location_id, enabled=True)
                    .with_for_update(skip_locked=True).first())
        if not settings:
            db.session.rollback()
            return None
        tz = tzu.location_tz_by_id(location_id)
        at, target = self._run_moment(settings, tz, tzu.as_aware_utc(now).astimezone(tz).date())
        since = tzu.as_aware_utc(settings.active_since) if settings.active_since else None
        if now < at or (since and at < since) or settings.last_run_week == target:
            db.session.rollback()
            return None
        # Claim this week before doing anything, so a crash can't publish it twice.
        settings.last_run_week = target
        db.session.commit()

        manual = ScheduledPublish.query.filter_by(location_id=location_id, week_start=target,
                                                  status="pending").first()
        if manual:
            return None  # the manager picked their own time for that week

        record = ScheduledPublish(location_id=location_id, week_start=target, publish_at=at,
                                  source="auto", status="done", created_by=settings.updated_by)
        try:
            result = self._copy_and_publish(location_id, target, tz)
        except Exception:
            db.session.rollback()
            log.exception("auto-schedule for location %s failed", location_id)
            result = {"published": 0, "copied": 0, "left_off": [], "reason": "Something went wrong."}
        record.result = result
        record.status = "done" if result["published"] or result.get("already_published") else "failed"
        record.finished_at = now
        db.session.add(record)
        db.session.commit()
        if not result.get("already_published"):  # someone already published it by hand: nothing to say
            self._tell_managers(location_id, *self._auto_summary(result, target), record)
        return {"location_id": location_id, "week_start": target.isoformat(), **result}

    # ── Copy last week, then publish ─────────────────────────────────────────
    def _week_shifts(self, location_id, monday, tz, status=None):
        ws, we = shift_svc._local_week(location_id, monday)
        q = Shift.query.filter(Shift.location_id == location_id, Shift.status != "cancelled",
                               Shift.start_time >= ws, Shift.start_time < we)
        if status:
            q = q.filter(Shift.status == status)
        return q.order_by(Shift.start_time).all()

    def _copy_and_publish(self, location_id, target, tz):
        copied, left_off = 0, []
        if not self._week_shifts(location_id, target, tz):
            for src in self._week_shifts(location_id, target - timedelta(days=7), tz):
                new = Shift(location_id=location_id, role_id=src.role_id,
                            start_time=_plus_week(src.start_time, tz), end_time=_plus_week(src.end_time, tz),
                            break_minutes=src.break_minutes, notes=src.notes, status="draft",
                            created_by=None, created_by_ai=False)
                db.session.add(new)
                db.session.flush()
                for b in src.breaks:
                    db.session.add(ShiftBreak(shift_id=new.shift_id, start_time=_plus_week(b.start_time, tz),
                                              end_time=_plus_week(b.end_time, tz)))
                for a in src.assignments:
                    p = check_placement(user_id=a.user_id, location_id=location_id, start=new.start_time,
                                        end=new.end_time, break_minutes=new.break_minutes, role_id=new.role_id,
                                        ignore_shift_ids=[new.shift_id],
                                        loan_from_location_id=a.loaned_from_location_id)
                    if p.errors or p.availability:
                        reason = (p.errors[0]["message"] if p.errors else p.availability)
                        left_off.append({"user_id": a.user_id, "name": (a.user.display_name or a.user.username) if a.user else None,
                                         "shift": _fmt_local(new.start_time, tz), "reason": reason})
                        continue
                    db.session.add(ShiftAssignment(shift_id=new.shift_id, user_id=a.user_id, assigned_by=None,
                                                   loaned_from_location_id=a.loaned_from_location_id))
                    db.session.flush()  # the next copied shift is checked against this one
                copied += 1
            db.session.commit()
        published = shift_svc.publish_drafts(location_id=location_id, day=target)
        out = {"published": published, "copied": copied, "left_off": left_off}
        if not published:
            if self._week_shifts(location_id, target, tz, status="published"):
                out["already_published"] = True
            else:
                out["reason"] = "There were no shifts last week to copy, and none next week."
        return out

    @staticmethod
    def _auto_summary(result, target):
        week = _week_label(target)
        if not result["published"]:
            return ("Auto-schedule: nothing published",
                    f"The week of {week} wasn't published. {result.get('reason', '')} Build it and publish it from the schedule.")
        n = result["published"]
        lines = [f"The week of {week} was published automatically ({n} shift{'s' if n != 1 else ''})."]
        lines.append("Copied from last week with the same people." if result["copied"]
                     else "Next week already had shifts, so those were published as they were.")
        if result["left_off"]:
            who = "; ".join(f"{x['name'] or 'Someone'} ({x['shift']}): {x['reason']}" for x in result["left_off"][:5])
            more = len(result["left_off"]) - 5
            lines.append(f"{len(result['left_off'])} left off, so those shifts are open: {who}"
                         + (f" and {more} more." if more > 0 else "."))
        return "Schedule published automatically", " ".join(lines)

    def _tell_managers(self, location_id, title, body, row):
        emps = Employment.query.filter_by(location_id=location_id, status="active").all()
        for e in emps:
            if e.role and e.role.name.lower() in MANAGER_ROLES:
                notif_svc.create(user_id=e.user_id, notif_type="schedule_auto_published", title=title, body=body,
                                 data={"location_id": location_id, "week_start": row.week_start.isoformat(),
                                       "publish_id": row.publish_id, "source": row.source})
