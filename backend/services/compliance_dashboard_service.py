# services/compliance_dashboard_service.py
"""The manager's compliance dashboard in one call (Workforce Rules Engine, milestone 5).
Everything about hours uses real punches; shifts are only used for who is expected."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from models import AttendanceException, Employment, Shift, ShiftAssignment, TimeEntry
from services.attendance_service import AttendanceService, EATING_RESET_MINUTES, _name, policy
from services.compliance_service import ComplianceService, assert_can_view
from services.pay_period_service import PayPeriodService
from utils import timezones as tzu
from utils.roles import OWNER_ROLES

compliance = ComplianceService()
attendance = AttendanceService()


def _run_minutes(t, now):
    """Minutes worked since clock-in or the last eating period of 30+ minutes."""
    start = tzu.as_aware_utc(t.clock_in)
    for b in sorted(t.breaks, key=lambda b: b.break_start):
        if b.break_end is None:
            continue
        mins = (tzu.as_aware_utc(b.break_end) - tzu.as_aware_utc(b.break_start)).total_seconds() / 60
        if (b.kind or ("eating" if mins >= EATING_RESET_MINUTES else "rest")) == "eating" and mins >= EATING_RESET_MINUTES:
            start = tzu.as_aware_utc(b.break_end)
    return (now - start).total_seconds() / 60, start


class ComplianceDashboardService:

    def get(self, *, caller_user_id, location_id, now=None):
        assert_can_view(caller_user_id, location_id)
        now = tzu.as_aware_utc(now or tzu.utc_now())
        tz = tzu.location_tz_by_id(location_id)
        today = now.astimezone(tz).date()
        day_lo, day_hi = tzu.day_bounds(tz, today)
        pol = policy(location_id)

        # ── Attendance now ──
        open_entries = [t for t in TimeEntry.query.filter(TimeEntry.clock_out.is_(None)).all()
                        if (t.shift.location_id if t.shift else None) == location_id
                        or (t.shift is None and Employment.query.filter_by(user_id=t.user_id, location_id=location_id,
                                                                            status="active").first())]
        working, approaching, overdue = [], [], []
        for t in open_entries:
            run, since = _run_minutes(t, now)
            on_break = any(b.break_end is None for b in t.breaks)
            row = {"user_id": t.user_id, "name": _name(t.user_id), "entry_id": t.entry_id,
                   "since": tzu.as_aware_utc(t.clock_in).isoformat(), "on_break": on_break,
                   "minutes_since_eating": round(run),
                   "eating_due_at": (since + timedelta(hours=5)).isoformat(),
                   "shift_end": tzu.as_aware_utc(t.shift.end_time).isoformat() if t.shift else None,
                   "minutes_past_shift_end": None}
            # Live check, so a forgotten punch shows even before the next sweep runs.
            if t.shift:
                past = (now - tzu.as_aware_utc(t.shift.end_time)).total_seconds() / 60
                if past > pol["late_clock_out_minutes"]:
                    row["minutes_past_shift_end"] = int(past)
            working.append(row)
            if not on_break and run >= 300:
                overdue.append(row)
            elif not on_break and run >= 300 - (pol["break_reminder_minutes"] or 30):
                approaching.append(row)

        shifts = (Shift.query.filter(Shift.location_id == location_id, Shift.status == "published",
                                     Shift.start_time < day_hi, Shift.end_time > day_lo).all())
        expected, not_in = [], []
        for s in shifts:
            start, end = tzu.as_aware_utc(s.start_time), tzu.as_aware_utc(s.end_time)
            for a in s.assignments:
                punched = TimeEntry.query.filter(TimeEntry.user_id == a.user_id,
                                                 TimeEntry.clock_in < end,
                                                 (TimeEntry.clock_out.is_(None)) | (TimeEntry.clock_out > start)).first()
                if punched:
                    continue
                row = {"user_id": a.user_id, "name": _name(a.user_id), "shift_id": s.shift_id,
                       "start": start.isoformat(), "end": end.isoformat()}
                if start > now:
                    expected.append(row)
                elif end > now:
                    row["minutes_late"] = int((now - start).total_seconds() // 60)
                    not_in.append(row)
        expected.sort(key=lambda r: r["start"])

        exc = AttendanceException.query.filter(AttendanceException.location_id == location_id,
                                               AttendanceException.kind != "break_reminder")
        open_exc = exc.filter(AttendanceException.status.in_(["open", "acknowledged"])).all()
        today_exc = exc.filter(AttendanceException.occurred_on == today).all()
        by_kind = {}
        for e in open_exc:
            by_kind[e.kind] = by_kind.get(e.kind, 0) + 1

        # ── Hours and overtime this work week (real punches) ──
        hours = []
        for emp in Employment.query.filter_by(location_id=location_id, status="active").all():
            if emp.role and emp.role.name.lower() in OWNER_ROLES:
                continue
            r = compliance.evaluate_employee(emp, location_id, today, now=now)
            rate = Decimal(str(emp.hourly_rate)) if emp.hourly_rate is not None else None
            ot = Decimal(str(r["overtime_hours"]))
            projected = next((f["facts"].get("projected_hours") for f in r["findings"] if f["code"] == "ON.OT.PROJECTED"), None)
            hours.append({
                "user_id": emp.user_id, "name": r["name"], "worked_hours": r["worked_hours"],
                "overtime_hours": r["overtime_hours"], "projected_hours": projected,
                "exempt": r["overtime_exempt_reason"],
                "status": ("overtime" if r["overtime_hours"] > 0 else "approaching" if projected or r["worked_hours"] >= 40
                           else "ok"),
                "overtime_cost": str((ot * rate * Decimal("1.5")).quantize(Decimal("0.01"))) if rate is not None else None,
                "overtime_premium": str((ot * rate * Decimal("0.5")).quantize(Decimal("0.01"))) if rate is not None else None,
                "exceptions": sum(1 for f in r["findings"] if f["severity"] == "exception"),
                "week_start": r["week_start"],
            })
        hours.sort(key=lambda h: (-h["overtime_hours"], -h["worked_hours"]))

        # ── Timesheets ──
        pp = PayPeriodService()
        current = pp.period_for(location_id, today)
        previous = pp.period_for(location_id, current.start_date - timedelta(days=1))
        periods = []
        for p in (previous, current):
            summary = pp.get(caller_user_id=caller_user_id, period_id=p.period_id)["summary"]
            periods.append({**pp._period_dict(p, today), "summary": summary})

        return {
            "location_id": location_id, "now": now.isoformat(), "date": today.isoformat(), "timezone": str(tz),
            "attendance": {"working": working, "expected": expected, "not_clocked_in": not_in,
                           "late_today": [attendance.serialize(e) for e in today_exc if e.kind == "late_arrival"],
                           "missed_clock_out": [attendance.serialize(e) for e in open_exc if e.kind in ("missed_clock_out", "auto_punch_out")]},
            "breaks": {"approaching": approaching, "overdue": overdue,
                       "missed_today": [attendance.serialize(e) for e in today_exc if e.kind == "missed_break"]},
            "hours": hours,
            "overtime_cost_total": str(sum((Decimal(h["overtime_cost"]) for h in hours if h["overtime_cost"]), Decimal("0.00"))),
            "open_exceptions": by_kind, "open_exception_total": len(open_exc),
            "periods": periods,
            "disclaimer": "Checked against Ontario's Employment Standards Act to help you review records. Not legal advice.",
        }
