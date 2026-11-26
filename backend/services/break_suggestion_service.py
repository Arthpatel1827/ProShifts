""""Breaks next" for managers: who at this store should go on break first.

A suggestion only; nothing is enforced or sent. For each person on the clock here:
* on a break now           → when they're due back (company break length)
* the shift has a scheduled break they haven't taken → that break's start time
* otherwise                → BREAK_DUE_AFTER_HOURS after they started working (or came back
                             from their last break); nobody is listed when their shift ends
                             before that.
Order: overdue (longest overdue first), then due soonest, then people on break.
"""
from datetime import timedelta

from flask import current_app

from models import Location, Shift, TimeEntry
from services.time_entry_service import TimeEntryService
from utils import timezones as tzu

DUE_SOON = timedelta(minutes=30)


def _full_name(user):
    name = (user.display_name or user.username or "").strip()
    return name.split("@")[0] if "@" in name and not user.display_name else name


def break_suggestions(location_id: int) -> dict:
    loc = Location.query.get(location_id)
    tz = tzu.location_tz(loc)
    now = tzu.utc_now()
    after = timedelta(hours=float(current_app.config.get("BREAK_DUE_AFTER_HOURS") or 5))
    entries = (TimeEntry.query.join(Shift, Shift.shift_id == TimeEntry.shift_id)
               .filter(Shift.location_id == location_id, TimeEntry.clock_out.is_(None)).all())

    rows = []
    for e in entries:
        shift, user = e.shift, e.user
        taken = sorted(e.breaks, key=lambda b: b.break_start)
        current = next((b for b in taken if b.break_end is None), None)
        base = {"user_id": e.user_id, "name": _full_name(user) if user else "Employee",
                "role": shift.role.name if shift.role else None,
                "shift_end": tzu.format_local_time(shift.end_time, tz)}
        if current:
            mins = TimeEntryService().get_clock_settings(e.user_id).get("break_duration_mins") or 30
            back = tzu.as_aware_utc(current.break_start) + timedelta(minutes=mins)
            rows.append({**base, "status": "on_break", "since": tzu.format_local_time(current.break_start, tz),
                         "due_at": tzu.format_local_time(back, tz), "reason": f"On break since "
                         f"{tzu.format_local_time(current.break_start, tz)}", "_key": (3, back)})
            continue

        last_end = max((tzu.as_aware_utc(b.break_end) for b in taken if b.break_end), default=None)
        working_since = last_end or tzu.as_aware_utc(e.clock_in)
        planned = [b for b in sorted(shift.breaks, key=lambda b: b.start_time)
                   if not last_end or tzu.as_aware_utc(b.start_time) > last_end]
        if planned and len(taken) < len(shift.breaks):
            due = tzu.as_aware_utc(planned[0].start_time)
            reason = f"Scheduled break {tzu.format_local_time(due, tz)}"
        else:
            due = working_since + after
            if due >= tzu.as_aware_utc(shift.end_time):
                continue                      # shift ends first: no break needed
            hours = (now - working_since).total_seconds() / 3600
            worked = f"{int(hours)}h {int(round((hours % 1) * 60))}m"
            reason = (f"Working {worked}" + (" since their last break" if last_end else ", no break yet")
                      + f" · due by {tzu.format_local_time(due, tz)}")
        status = "overdue" if now >= due else ("due_soon" if due - now <= DUE_SOON else "later")
        rank = {"overdue": 0, "due_soon": 1, "later": 2}[status]
        rows.append({**base, "status": status, "due_at": tzu.format_local_time(due, tz),
                     "minutes": int((due - now).total_seconds() // 60), "reason": reason,
                     "_key": (rank, due)})

    rows.sort(key=lambda r: r["_key"])
    for r in rows:
        r.pop("_key")
    return {"location_id": location_id, "now": tzu.format_local_time(now, tz),
            "due_after_hours": after.total_seconds() / 3600, "people": rows}
