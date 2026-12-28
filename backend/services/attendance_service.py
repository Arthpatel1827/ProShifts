# services/attendance_service.py
"""Attendance rules (Workforce Rules Engine, milestone 3).

- Each store's clock-in / clock-out windows, late grace, missed-punch timing, auto punch-out and
  rounding come from its labor_policy row (defaults = ProShifts' original ±15 minutes).
- Exceptions (late, early departure, missed clock-in/out, no-show, unscheduled punch, auto
  punch-out, missed eating period, overtime) are recorded once each (dedupe_key) and the store's
  managers are told once.
- Nothing here edits what an employee actually punched. Auto punch-out writes a clock-out that is
  marked `system`, audited and flagged for review; rounding writes separate payable times.
- sweep() runs every minute from Celery beat (workers/tasks.py). It is idempotent.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError

from extensions import db
from models import (AttendanceException, Company, Employment, LaborPolicy, Location, Shift, TimeEntry,
                    TimeEntryAudit)
from services.notification_service import NotificationService
from utils import timezones as tzu
from utils.roles import MANAGER_ROLES

log = logging.getLogger("proshifts.attendance")
notif = NotificationService()

DEFAULTS = {"early_clock_in_minutes": 15, "late_clock_in_minutes": 15, "early_clock_out_minutes": 15,
            "late_clock_out_minutes": 15, "late_grace_minutes": 5, "missed_clock_in_minutes": 15,
            "auto_punch_out_minutes": None, "rounding_minutes": 0, "break_reminder_minutes": 30}
LIMITS = {"early_clock_in_minutes": (0, 240), "late_clock_in_minutes": (0, 240), "early_clock_out_minutes": (0, 240),
          "late_clock_out_minutes": (0, 240), "late_grace_minutes": (0, 60), "missed_clock_in_minutes": (5, 240),
          "auto_punch_out_minutes": (15, 720), "break_reminder_minutes": (0, 120)}
ROUNDING_STEPS = (0, 5, 6, 10, 15)
ROUNDING_NOTE = ("Ontario requires paying for all hours worked. Rounding must not reduce pay over time; "
                 "ProShifts keeps the actual punches and pays from separate rounded times.")

KINDS = {   # kind -> (severity, title)
    "late_arrival": ("warning", "Late arrival"),
    "repeated_lates": ("exception", "Late 3 times in 30 days"),
    "early_departure": ("warning", "Left early"),
    "worked_beyond_shift": ("info", "Worked past the scheduled end"),
    "missed_clock_in": ("warning", "Hasn't clocked in"),
    "no_show": ("exception", "No-show"),
    "missed_clock_out": ("exception", "Didn't clock out"),
    "auto_punch_out": ("exception", "Clocked out automatically"),
    "unscheduled_punch": ("info", "Clocked in without a shift"),
    "missed_break": ("exception", "No eating period after 5 hours"),
    "approaching_overtime": ("warning", "Heading into overtime"),
    "overtime": ("info", "In overtime this week"),
}
EATING_RESET_MINUTES = 30


def policy(location_id) -> dict:
    row = LaborPolicy.query.get(location_id) if location_id else None
    return {k: (getattr(row, k) if row is not None else v) for k, v in DEFAULTS.items()}


def validate_policy_fields(data: dict) -> dict:
    """Attendance fields from a policy update, checked. Raises ValueError."""
    out = {}
    for key in DEFAULTS:
        if key not in data:
            continue
        val = data[key]
        if key == "auto_punch_out_minutes" and val in (None, ""):
            out[key] = None
            continue
        try:
            val = int(val)
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be a whole number of minutes")
        if key == "rounding_minutes":
            if val not in ROUNDING_STEPS:
                raise ValueError("rounding_minutes must be 0 (off), 5, 6, 10 or 15")
        else:
            lo, hi = LIMITS[key]
            if not lo <= val <= hi:
                raise ValueError(f"{key} must be between {lo} and {hi} minutes")
        out[key] = val
    return out


def round_to(dt: datetime, minutes: int) -> datetime:
    """Nearest step, halves up. In UTC: 5–15 minute steps divide an hour, so the result is the
    same on every clock."""
    if not minutes:
        return tzu.as_aware_utc(dt)
    dt = tzu.as_aware_utc(dt)
    base = dt.replace(minute=0, second=0, microsecond=0)
    secs, step = (dt - base).total_seconds(), minutes * 60
    n = int(secs // step)
    if secs - n * step >= step / 2:
        n += 1
    return base + timedelta(seconds=n * step)


def entry_location(entry: TimeEntry):
    if entry.shift and entry.shift.location_id:
        return entry.shift.location_id
    # M7.1 (N2): a punch with no shift belongs to the store that pays it, the same rule the
    # timesheets use, so corrections and period locks find the approval that actually paid it.
    from services.holiday_service import shiftless_store
    return shiftless_store(entry)[0]


def managers_of(location_id):
    return [e.user_id for e in Employment.query.filter_by(location_id=location_id, status="active").all()
            if e.role and e.role.name.lower() in MANAGER_ROLES]


def _name(user_id):
    from models import AppUser
    u = AppUser.query.get(user_id)
    return (u.display_name or u.username) if u else "Someone"


class AttendanceService:

    # ── Recording ────────────────────────────────────────────────────────────────
    def record(self, *, kind, user_id, location_id, occurred_on, dedupe_key, shift_id=None, entry_id=None,
               minutes=None, details=None, notify_managers=True, notify_employee=None):
        """Insert once; returns the new row or None when it already exists. Commits."""
        loc = Location.query.get(location_id) if location_id else None
        comp_id = loc.comp_id if loc else None
        if comp_id is None:
            emp = Employment.query.filter_by(user_id=user_id).first()
            comp_id = emp.comp_id if emp else None
        if comp_id is None:
            return None
        severity, title = KINDS[kind]
        row = AttendanceException(comp_id=comp_id, location_id=location_id, user_id=user_id, shift_id=shift_id,
                                  entry_id=entry_id, kind=kind, severity=severity, occurred_on=occurred_on,
                                  minutes=minutes, details=details or {}, status="open", dedupe_key=dedupe_key,
                                  history=[])
        try:
            with db.session.begin_nested():
                db.session.add(row)
        except IntegrityError:
            return None
        db.session.commit()
        if notify_managers and location_id:
            body = f"{_name(user_id)}: {self.describe(row)}"
            for m in managers_of(location_id):
                if m != user_id:
                    notif.create(user_id=m, notif_type="attendance", title=title, body=body,
                                 data={"exception_id": row.exception_id, "kind": kind, "location_id": location_id})
        if notify_employee:
            notif.create(user_id=user_id, notif_type="attendance", title=notify_employee[0], body=notify_employee[1],
                         data={"exception_id": row.exception_id, "kind": kind})
        return row

    @staticmethod
    def describe(row) -> str:
        m = row.minutes
        d = row.details or {}
        return {
            "late_arrival": f"clocked in {m} min after the shift started.",
            "repeated_lates": f"{d.get('count', 3)} late arrivals in the last 30 days.",
            "early_departure": f"clocked out {m} min before the shift ended.",
            "worked_beyond_shift": f"clocked out {m} min after the shift ended.",
            "missed_clock_in": f"hasn't clocked in; the shift started {m} min ago.",
            "no_show": "didn't clock in for their shift.",
            "missed_clock_out": f"still clocked in {m} min after the shift ended.",
            "auto_punch_out": "was clocked out at the scheduled end by the store's auto punch-out. Please check the time.",
            "unscheduled_punch": "clocked in without a scheduled shift.",
            "missed_break": f"has worked {m} min without a 30-minute eating period.",
            "approaching_overtime": f"is scheduled for {d.get('projected_hours')} hours this week (overtime after 44).",
            "overtime": f"has worked {d.get('worked_hours')} hours this week ({d.get('overtime_hours')} overtime).",
        }.get(row.kind, row.kind)

    # ── Punch hooks (called by TimeEntryService after a punch is committed) ──────────
    def after_clock_in(self, entry: TimeEntry):
        try:
            self._after_clock_in(entry)
        except Exception:  # never undo or block a punch because of a follow-up check
            db.session.rollback()
            log.exception("attendance check after clock-in failed for entry %s", entry.entry_id)

    def _after_clock_in(self, entry):
        loc_id = entry_location(entry)
        tz = tzu.location_tz_by_id(loc_id)
        when = tzu.as_aware_utc(entry.clock_in)
        day = when.astimezone(tz).date()
        pol = policy(loc_id)
        self._round(entry, pol)
        if not entry.shift_id:
            self.record(kind="unscheduled_punch", user_id=entry.user_id, location_id=loc_id, occurred_on=day,
                        entry_id=entry.entry_id, dedupe_key=f"unscheduled:{entry.entry_id}")
        else:
            start = tzu.as_aware_utc(entry.shift.start_time)
            late = (when - start).total_seconds() / 60
            if late > pol["late_grace_minutes"]:
                self.record(kind="late_arrival", user_id=entry.user_id, location_id=loc_id, occurred_on=day,
                            shift_id=entry.shift_id, entry_id=entry.entry_id, minutes=int(late),
                            dedupe_key=f"late:{entry.shift_id}:{entry.user_id}")
                since = day - timedelta(days=30)
                count = AttendanceException.query.filter(
                    AttendanceException.user_id == entry.user_id, AttendanceException.kind == "late_arrival",
                    AttendanceException.occurred_on > since).count()
                if count >= 3:
                    self.record(kind="repeated_lates", user_id=entry.user_id, location_id=loc_id, occurred_on=day,
                                details={"count": count}, dedupe_key=f"repeated_lates:{entry.user_id}:{day.isoformat()[:7]}")
        self._overtime_check(entry.user_id, loc_id, day, projected=True)

    def after_clock_out(self, entry: TimeEntry):
        try:
            self._after_clock_out(entry)
        except Exception:
            db.session.rollback()
            log.exception("attendance check after clock-out failed for entry %s", entry.entry_id)

    def _after_clock_out(self, entry):
        loc_id = entry_location(entry)
        tz = tzu.location_tz_by_id(loc_id)
        out = tzu.as_aware_utc(entry.clock_out)
        day = out.astimezone(tz).date()
        pol = policy(loc_id)
        self._round(entry, pol)
        if entry.shift_id and not entry.auto_punched_out:
            end = tzu.as_aware_utc(entry.shift.end_time)
            diff = (out - end).total_seconds() / 60
            if -diff > pol["late_grace_minutes"]:
                self.record(kind="early_departure", user_id=entry.user_id, location_id=loc_id, occurred_on=day,
                            shift_id=entry.shift_id, entry_id=entry.entry_id, minutes=int(-diff),
                            dedupe_key=f"early:{entry.entry_id}")
            elif diff > pol["late_grace_minutes"]:
                self.record(kind="worked_beyond_shift", user_id=entry.user_id, location_id=loc_id, occurred_on=day,
                            shift_id=entry.shift_id, entry_id=entry.entry_id, minutes=int(diff),
                            notify_managers=False, dedupe_key=f"beyond:{entry.entry_id}")
        self._overtime_check(entry.user_id, loc_id, day, projected=False)

    def _round(self, entry, pol):
        step = pol["rounding_minutes"]
        if not step:
            return
        changed = False
        for actual, payable in (("clock_in", "payable_clock_in"), ("clock_out", "payable_clock_out")):
            value = getattr(entry, actual)
            if value is None or getattr(entry, payable) is not None:
                continue
            rounded = round_to(value, step)
            setattr(entry, payable, rounded)
            if rounded != tzu.as_aware_utc(value):
                db.session.add(TimeEntryAudit(entry_id=entry.entry_id, changed_by=None, action=f"payable_{actual}",
                                              old_value=tzu.as_aware_utc(value).isoformat(), new_value=rounded.isoformat(),
                                              reason=f"Store rounding policy: nearest {step} minutes (actual time kept)"))
            changed = True
        if changed:
            db.session.commit()

    def _overtime_check(self, user_id, loc_id, day, projected):
        from services.compliance_service import ComplianceService
        emp = Employment.query.filter_by(user_id=user_id, location_id=loc_id, status="active").first()
        if not emp:
            return
        res = ComplianceService().evaluate_employee(emp, loc_id, day)
        codes = {f["code"]: f for f in res["findings"]}
        week = res["week_start"]
        if res["overtime_hours"] > 0:
            self.record(kind="overtime", user_id=user_id, location_id=loc_id, occurred_on=day,
                        details={"worked_hours": res["worked_hours"], "overtime_hours": res["overtime_hours"]},
                        dedupe_key=f"overtime:{user_id}:{week}")
        elif projected and "ON.OT.PROJECTED" in codes:
            self.record(kind="approaching_overtime", user_id=user_id, location_id=loc_id, occurred_on=day,
                        details={"projected_hours": codes["ON.OT.PROJECTED"]["facts"].get("projected_hours")},
                        dedupe_key=f"approaching_ot:{user_id}:{week}")

    # ── The every-minute sweep ─────────────────────────────────────────────────────
    def sweep(self, now=None):
        now = tzu.as_aware_utc(now or tzu.utc_now())
        done = []
        done += self._missed_clock_ins(now)
        done += self._open_entries(now)
        from services.pay_period_service import PayPeriodService
        done += PayPeriodService().reminders(now)
        return done

    def _missed_clock_ins(self, now):
        out = []
        shifts = Shift.query.filter(Shift.status == "published", Shift.start_time <= now,
                                    Shift.end_time >= now - timedelta(hours=12)).all()
        for s in shifts:
            pol = policy(s.location_id)
            tz = tzu.location_tz_by_id(s.location_id)
            start, end = tzu.as_aware_utc(s.start_time), tzu.as_aware_utc(s.end_time)
            for a in s.assignments:
                punched = TimeEntry.query.filter(
                    TimeEntry.user_id == a.user_id,
                    db.or_(TimeEntry.shift_id == s.shift_id,
                           db.and_(TimeEntry.clock_in < end, db.or_(TimeEntry.clock_out.is_(None),
                                                                    TimeEntry.clock_out > start)))).first()
                if punched:
                    continue
                day = start.astimezone(tz).date()
                if now >= end:
                    r = self.record(kind="no_show", user_id=a.user_id, location_id=s.location_id, occurred_on=day,
                                    shift_id=s.shift_id, dedupe_key=f"no_show:{s.shift_id}:{a.user_id}")
                elif now >= start + timedelta(minutes=pol["missed_clock_in_minutes"]):
                    late = int((now - start).total_seconds() // 60)
                    r = self.record(kind="missed_clock_in", user_id=a.user_id, location_id=s.location_id,
                                    occurred_on=day, shift_id=s.shift_id, minutes=late,
                                    dedupe_key=f"missed_in:{s.shift_id}:{a.user_id}",
                                    notify_employee=("You haven't clocked in",
                                                     "Your shift has started. Clock in, or tell your manager if you can't make it."))
                else:
                    r = None
                if r:
                    out.append((r.kind, a.user_id))
        return out

    def _open_entries(self, now):
        out = []
        for t in TimeEntry.query.filter(TimeEntry.clock_out.is_(None)).all():
            loc_id = entry_location(t)
            pol = policy(loc_id)
            tz = tzu.location_tz_by_id(loc_id)
            started = tzu.as_aware_utc(t.clock_in)
            if t.shift:
                end = tzu.as_aware_utc(t.shift.end_time)
                over = (now - end).total_seconds() / 60
                if over > pol["late_clock_out_minutes"]:
                    r = self.record(kind="missed_clock_out", user_id=t.user_id, location_id=loc_id,
                                    occurred_on=end.astimezone(tz).date(), shift_id=t.shift_id, entry_id=t.entry_id,
                                    minutes=int(over), dedupe_key=f"missed_out:{t.entry_id}",
                                    notify_employee=("You're still clocked in", "Your shift has ended. Clock out now."))
                    if r:
                        out.append((r.kind, t.user_id))
                auto = pol["auto_punch_out_minutes"]
                if auto is not None and over >= auto:
                    self._auto_punch_out(t, end, loc_id, tz, auto)
                    out.append(("auto_punch_out", t.user_id))
                    continue
            elif (now - started) > timedelta(hours=16):
                r = self.record(kind="missed_clock_out", user_id=t.user_id, location_id=loc_id,
                                occurred_on=started.astimezone(tz).date(), entry_id=t.entry_id,
                                minutes=int((now - started).total_seconds() // 60), dedupe_key=f"missed_out:{t.entry_id}")
                if r:
                    out.append((r.kind, t.user_id))
            out += self._break_check(t, now, loc_id, pol, tz)
        return out

    def _auto_punch_out(self, t, end, loc_id, tz, auto):
        """Close the entry at the scheduled end, marked as the system's, audited and flagged."""
        locked = TimeEntry.query.filter_by(entry_id=t.entry_id).with_for_update().first()
        if locked is None or locked.clock_out is not None:
            db.session.rollback()
            return
        at = max(end, tzu.as_aware_utc(locked.clock_in))
        for b in locked.breaks:
            if b.break_end is None:
                b.break_end = max(at, tzu.as_aware_utc(b.break_start))
                b.duration_minutes = int((tzu.as_aware_utc(b.break_end) - tzu.as_aware_utc(b.break_start)).total_seconds() // 60)
        total = (at - tzu.as_aware_utc(locked.clock_in)).total_seconds() / 60
        company = Company.query.get(Location.query.get(loc_id).comp_id) if loc_id else None
        if not (company and company.paid_break):
            total -= sum(b.duration_minutes or 0 for b in locked.breaks)
        locked.clock_out, locked.total_minutes = at, max(int(total), 0)
        locked.clock_out_source, locked.auto_punched_out = "system", True
        db.session.add(TimeEntryAudit(entry_id=locked.entry_id, changed_by=None, action="auto_punch_out",
                                      old_value=None, new_value=at.isoformat(),
                                      reason=f"No clock-out {auto} min after the scheduled end: closed at the scheduled "
                                             f"end by the store's auto punch-out policy. Please check the real time."))
        db.session.commit()
        self.record(kind="auto_punch_out", user_id=locked.user_id, location_id=loc_id,
                    occurred_on=at.astimezone(tz).date(), shift_id=locked.shift_id, entry_id=locked.entry_id,
                    dedupe_key=f"auto_out:{locked.entry_id}",
                    notify_employee=("You were clocked out automatically",
                                     "You didn't clock out, so you were clocked out at your scheduled end. "
                                     "Tell your manager if you worked longer."))
        self.after_clock_out(locked)

    def _break_check(self, t, now, loc_id, pol, tz):
        if not loc_id:
            return []
        emp = (Employment.query.filter_by(user_id=t.user_id, location_id=loc_id, status="active").first()
               or Employment.query.filter_by(user_id=t.user_id, comp_id=Location.query.get(loc_id).comp_id,
                                             status="active").order_by(Employment.emp_id).first())
        if (emp and (emp.labor_classification or "standard") == "it_professional"
                and emp.classification_confirmed_at is not None):
            return []          # confirmed IT professionals are outside Part VII (O. Reg. 285/01 s. 4(3)(b))
        if any(b.break_end is None for b in t.breaks):
            return []
        run_start = tzu.as_aware_utc(t.clock_in)
        for b in sorted(t.breaks, key=lambda b: b.break_start):
            mins = (tzu.as_aware_utc(b.break_end) - tzu.as_aware_utc(b.break_start)).total_seconds() / 60
            kind = b.kind or ("eating" if mins >= EATING_RESET_MINUTES else "rest")
            if kind == "eating" and mins >= EATING_RESET_MINUTES:
                run_start = tzu.as_aware_utc(b.break_end)
        run = (now - run_start).total_seconds() / 60
        key = f"{t.entry_id}:{int(run_start.timestamp())}"
        due = run_start + timedelta(hours=5)
        if run >= 300:
            r = self.record(kind="missed_break", user_id=t.user_id, location_id=loc_id,
                            occurred_on=now.astimezone(tz).date(), entry_id=t.entry_id, minutes=int(run),
                            dedupe_key=f"missed_break:{key}",
                            notify_employee=("Take your eating period now",
                                             "You've worked 5 hours without a 30-minute eating period."))
            return [("missed_break", t.user_id)] if r else []
        if pol["break_reminder_minutes"] and run >= 300 - pol["break_reminder_minutes"]:
            # A reminder is a notification only, not an exception; the dedupe row is kept private.
            # Claim the reminder first (unique dedupe key), then notify: two sweeps running at once
            # can't both send it.
            reminder_key = f"break_reminder:{key}"
            if not AttendanceException.query.filter_by(dedupe_key=reminder_key).first():
                row = AttendanceException(comp_id=Location.query.get(loc_id).comp_id,
                                          location_id=loc_id, user_id=t.user_id, entry_id=t.entry_id,
                                          kind="break_reminder", severity="info", occurred_on=now.astimezone(tz).date(),
                                          status="resolved", dedupe_key=reminder_key, history=[])
                try:
                    with db.session.begin_nested():
                        db.session.add(row)
                    db.session.commit()
                except IntegrityError:
                    db.session.rollback()
                    return []
                notif.create(user_id=t.user_id, notif_type="break_reminder", title="Eating period coming up",
                             body=f"Take a 30-minute eating period by {tzu.format_local_time(due, tz)}.",
                             data={"entry_id": t.entry_id})
                return [("break_reminder", t.user_id)]
        return []

    # ── Review ─────────────────────────────────────────────────────────────────────
    def list(self, *, caller_user_id, location_id, status=None, kind=None, user_id=None, date_from=None, date_to=None):
        from services.compliance_service import assert_can_view
        own_only = False
        try:
            assert_can_view(caller_user_id, location_id)
        except PermissionError:
            if user_id is not None and int(user_id) == caller_user_id:
                own_only = True
            else:
                raise
        q = AttendanceException.query.filter(AttendanceException.location_id == location_id,
                                             AttendanceException.kind != "break_reminder")
        if own_only or user_id is not None:
            q = q.filter(AttendanceException.user_id == int(user_id))
        if status:
            q = q.filter(AttendanceException.status.in_(status.split(",")))
        if kind:
            q = q.filter(AttendanceException.kind.in_(kind.split(",")))
        if date_from:
            q = q.filter(AttendanceException.occurred_on >= tzu.parse_date(date_from))
        if date_to:
            q = q.filter(AttendanceException.occurred_on <= tzu.parse_date(date_to))
        rows = q.order_by(AttendanceException.occurred_on.desc(), AttendanceException.exception_id.desc()).limit(500).all()
        return [self.serialize(r) for r in rows]

    def mine(self, *, user_id, limit=100):
        rows = (AttendanceException.query.filter(AttendanceException.user_id == user_id,
                                                 AttendanceException.kind != "break_reminder")
                .order_by(AttendanceException.occurred_on.desc()).limit(limit).all())
        return [self.serialize(r) for r in rows]

    def resolve(self, *, caller_user_id, exception_id, status, note=None):
        from services.compliance_service import assert_can_change, assert_can_view
        row = AttendanceException.query.get(exception_id)
        if not row or row.kind == "break_reminder":
            raise LookupError("Exception not found")
        if status not in ("acknowledged", "resolved", "dismissed", "open"):
            raise ValueError("status must be acknowledged, resolved, dismissed or open")
        if status == "acknowledged":
            assert_can_view(caller_user_id, row.location_id)
        else:
            assert_can_change(caller_user_id, row.location_id)
        note = (note or "").strip()
        if status in ("resolved", "dismissed") and not note:
            raise ValueError("Add a note saying what was done")
        history = list(row.history or [])
        history.append({"by": caller_user_id, "at": datetime.utcnow().isoformat(), "from": row.status, "to": status,
                        "note": note or None})
        row.history = history
        row.status = status
        if status in ("resolved", "dismissed"):
            row.resolved_by, row.resolved_at, row.resolution_note = caller_user_id, datetime.utcnow(), note
        elif status == "open":
            row.resolved_by = row.resolved_at = row.resolution_note = None
        db.session.commit()
        return self.serialize(row)

    def serialize(self, r):
        severity, title = KINDS.get(r.kind, ("info", r.kind))
        return {"exception_id": r.exception_id, "location_id": r.location_id, "user_id": r.user_id,
                "name": _name(r.user_id), "shift_id": r.shift_id, "entry_id": r.entry_id, "kind": r.kind,
                "title": title, "severity": r.severity, "occurred_on": r.occurred_on.isoformat(),
                "minutes": r.minutes, "description": self.describe(r), "details": r.details or {},
                "status": r.status, "resolved_by": r.resolved_by,
                "resolved_at": r.resolved_at.isoformat() if r.resolved_at else None,
                "resolution_note": r.resolution_note, "history": r.history or [],
                "created_at": r.created_at.isoformat() if r.created_at else None}
