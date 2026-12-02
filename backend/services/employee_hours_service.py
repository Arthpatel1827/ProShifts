"""Hours and cost per employee for one store and one week (Analytics → "Hours & cost by employee").

Only shifts at this store count, so someone who works at two stores, or was borrowed for one
shift, shows here exactly the hours they did here. Each person is costed at the rate of the job
the hours belong to: their job at this store, or for a loan, their job at their own store.

* scheduled: paid hours of their non-cancelled shifts here this week (shift minus break)
* worked:    finished time entries for those shifts (clock-in to clock-out, unpaid breaks out)
* overtime:  hours above the weekly threshold (OVERTIME_WEEKLY_HOURS), counted over the whole
             week at every store of the company, for people who are overtime-eligible; shown
             so a manager can see who is over, not split per store.
"""
from collections import defaultdict
from datetime import datetime, timezone

from flask import current_app

from models import Employment, Location, Shift, ShiftAssignment, TimeEntry
from utils import timezones as tzu
from utils.roles import GENERAL_MANAGER, emp_level


def _paid_minutes(shift):
    return max((shift.end_time - shift.start_time).total_seconds() / 60 - (shift.break_minutes or 0), 0)


def employee_hours(location_id: int, week_start=None) -> dict:
    loc = Location.query.get(location_id)
    tz = tzu.location_tz(loc)
    monday = tzu.week_monday(tzu.parse_date(week_start) or tzu.local_today(tz))
    ws, we = tzu.week_bounds(tz, monday)
    threshold = float(current_app.config.get("OVERTIME_WEEKLY_HOURS") or 40)

    shifts = Shift.query.filter(Shift.location_id == location_id, Shift.status != "cancelled",
                                Shift.start_time >= ws, Shift.start_time < we).all()
    shift_ids = [s.shift_id for s in shifts]
    scheduled = defaultdict(float)           # user_id -> minutes
    loaned_from = {}                         # user_id -> home location id
    for s in shifts:
        for a in s.assignments:
            scheduled[a.user_id] += _paid_minutes(s)
            if a.loaned_from_location_id:
                loaned_from[a.user_id] = a.loaned_from_location_id

    worked, on_clock = defaultdict(float), set()
    if shift_ids:
        for e in TimeEntry.query.filter(TimeEntry.shift_id.in_(shift_ids)).all():
            if e.clock_out is None:
                on_clock.add(e.user_id)
            else:
                worked[e.user_id] += e.total_minutes or 0

    staff = {e.user_id: e for e in Employment.query.filter_by(location_id=location_id, status="active").all()
             if e.user and emp_level(e) < GENERAL_MANAGER}
    people = set(staff) | set(scheduled) | set(worked)

    rows = []
    for uid in people:
        emp = staff.get(uid) or Employment.query.filter_by(user_id=uid, location_id=location_id).first()
        if emp is None and uid in loaned_from:
            emp = Employment.query.filter_by(user_id=uid, location_id=loaned_from[uid], status="active").first()
        if emp is None or emp.user is None:
            continue
        rate = float(emp.hourly_rate) if emp.hourly_rate is not None else None

        # Overtime: whole week, every store of the company.
        week_minutes = sum(
            _paid_minutes(a.shift) for a in
            ShiftAssignment.query.join(Shift, Shift.shift_id == ShiftAssignment.shift_id)
            .join(Location, Location.loc_id == Shift.location_id)
            .filter(ShiftAssignment.user_id == uid, Location.comp_id == loc.comp_id,
                    Shift.status != "cancelled", Shift.start_time >= ws, Shift.start_time < we).all())
        overtime = max(week_minutes / 60 - threshold, 0) if emp.overtime_eligible else 0.0

        sched_h, worked_h = scheduled[uid] / 60, worked[uid] / 60
        rows.append({
            "user_id": uid,
            "name": emp.user.display_name or emp.user.username,
            "role": emp.role.name if emp.role else None,
            "employment_type": emp.employment_type,
            "hourly_rate": rate,
            "scheduled_hours": round(sched_h, 2),
            "worked_hours": round(worked_h, 2),
            "on_the_clock": uid in on_clock,
            "overtime_hours": round(overtime, 2),
            "max_hours_week": emp.max_hours_week,
            "scheduled_cost": round(sched_h * rate, 2) if rate is not None else None,
            "worked_cost": round(worked_h * rate, 2) if rate is not None else None,
            "loaned_from": (Location.query.get(loaned_from[uid]).loc_name
                            if uid in loaned_from and uid not in staff else None),
        })
    rows.sort(key=lambda r: (-r["scheduled_hours"], r["name"] or ""))

    def total(key):
        return round(sum(r[key] or 0 for r in rows), 2)
    return {
        "location_id": location_id, "location_name": loc.loc_name, "timezone": loc.timezone,
        "week_start": monday.isoformat(), "overtime_threshold": threshold,
        "employees": rows,
        "totals": {k: total(k) for k in ("scheduled_hours", "worked_hours", "overtime_hours",
                                          "scheduled_cost", "worked_cost")},
        "missing_rates": [r["name"] for r in rows if r["hourly_rate"] is None],
        "as_of": datetime.now(timezone.utc).isoformat(),
    }
