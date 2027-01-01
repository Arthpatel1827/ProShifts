# services/pay_period_service.py
"""Pay periods and timesheet closing (Workforce Rules Engine, milestone 4).

- Periods are weekly or biweekly per store, counted from an anchor date (store-local dates).
- A timesheet = one employee's time AT THIS STORE in the period: scheduled vs worked, regular vs
  overtime (overtime from the rules engine, which counts hours at every store of the employer,
  per ESA work week), eating and rest breaks, missing punches, manager corrections, attendance
  exceptions and unresolved compliance findings.
- Approving freezes the numbers (snapshot + rule-set versions). Closing needs every timesheet
  approved and no open punches; afterwards time in the period can't be corrected. Only an owner
  (Owner / General Manager) can reopen, with a reason; every close and reopen is kept in history.
- The CSV export reads the frozen snapshots, so it always matches what was approved.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy.exc import IntegrityError

from extensions import db
from models import (AttendanceException, Employment, LaborPolicy, Location, PayPeriod, PayrollExport, Shift,
                    ShiftAssignment, TimeEntry, TimeEntryAudit, TimesheetApproval)
from rules.engine import work_spans, work_week_start
from services.compliance_service import ComplianceService, _employment_at, _role
from utils import timezones as tzu
from utils.roles import APPROVER_ROLES, MANAGER_ROLES, OWNER_ROLES

FREQUENCIES = {"weekly": 7, "biweekly": 14}
compliance = ComplianceService()


def _can(user_id, location_id, roles, what):
    if _role(_employment_at(user_id, location_id)) not in roles:
        raise PermissionError(what)


def _same_company_employment(user_id, location_id):
    """The employee's job at this store, else their job at another store of the SAME company
    (loans between stores). Never a job at another company: that would leak their name, email
    and pay rate across tenants."""
    emp = _employment_at(user_id, location_id)
    if emp:
        return emp
    loc = Location.query.get(location_id)
    if not loc:
        return None
    return (Employment.query.filter_by(user_id=user_id, comp_id=loc.comp_id)
            .order_by(Employment.status != "active", Employment.emp_id).first())


def _require_employee(user_id, location_id):
    if _same_company_employment(user_id, location_id) is None:
        raise LookupError("Employee not found at this company")


def _h(minutes):
    return round(minutes / 60, 2)


# Only periods that ended this recently get the "timesheets to approve" alert.
REMINDER_LOOKBACK_DAYS = 7


def _holidays_between(lo, hi):
    from rules.holidays import holidays_between
    return holidays_between(lo, hi)


def _holiday_name(d):
    from rules.holidays import holiday_name
    return holiday_name(d)


def _holiday_detail(snapshot):
    """One readable line per holiday part paid in this export: date, path, window and formula."""
    parts = []
    for it in snapshot.get("holidays") or []:
        for pay in it.get("payable") or []:
            if pay.get("already_paid_in_period"):
                continue
            label = f"{it.get('holiday_name')} {it.get('holiday_date')}"
            if pay.get("part") == "substitute":
                label += f" (substitute {pay.get('pay_date')})"
            if it.get("external"):
                # One payment, one reference: the provider's amount replaces the calculation (R1).
                hours = it["external"].get("hours_treatment")
                parts.append(f"{label}: PROVIDER {it['external'].get('reference')}"
                             f"{'; holiday hours ' + hours if hours else ''}"
                             f"{'; carried from ' + pay['carried_from'] + ' (overdue)' if pay.get('carried_from') else ''}"
                             f" -> {pay.get('holiday_pay')}")
                continue
            how = (it.get("decision") or {}).get("path") or ""
            carried = f"; carried from {pay['carried_from']} (overdue)" if pay.get("carried_from") else ""
            parts.append(f"{label}: {how}; {pay.get('window_start')}..{pay.get('window_end')}; "
                         f"{pay.get('formula') or ''}{carried} -> {pay.get('holiday_pay')}")
    return " | ".join(parts)

class PayPeriodService:

    # ── Settings and period dates ────────────────────────────────────────────────
    @staticmethod
    def settings(location_id):
        row = LaborPolicy.query.get(location_id)
        week_day = row.week_start_day if row else 0
        freq = (row.pay_frequency if row else None) or "biweekly"
        anchor = row.pay_period_anchor if row and row.pay_period_anchor else None
        if anchor is None:
            d0 = date(2026, 1, 1)
            anchor = d0 - timedelta(days=(d0.weekday() - week_day) % 7)
        return freq, anchor

    @staticmethod
    def validate_settings(data):
        out = {}
        if "pay_frequency" in data:
            if data["pay_frequency"] not in FREQUENCIES:
                raise ValueError("pay_frequency must be weekly or biweekly")
            out["pay_frequency"] = data["pay_frequency"]
        if "pay_period_anchor" in data:
            if data["pay_period_anchor"] in (None, ""):
                out["pay_period_anchor"] = None
            else:
                d = tzu.parse_date(data["pay_period_anchor"])
                if not d:
                    raise ValueError("pay_period_anchor must be YYYY-MM-DD")
                out["pay_period_anchor"] = d
        if "holiday_history_start" in data:
            v = data["holiday_history_start"]
            d = tzu.parse_date(v) if v else None
            if v and not d:
                raise ValueError("holiday_history_start must be YYYY-MM-DD")
            out["holiday_history_start"] = d
        return out

    def bounds_for(self, location_id, day: date):
        freq, anchor = self.settings(location_id)
        length = FREQUENCIES[freq]
        k = (day - anchor).days // length
        start = anchor + timedelta(days=k * length)
        return start, start + timedelta(days=length - 1)

    def period_for(self, location_id, day: date) -> PayPeriod:
        start, end = self.bounds_for(location_id, day)
        row = PayPeriod.query.filter_by(location_id=location_id, start_date=start).first()
        if row is None:
            # A row may exist with other bounds after a settings change: keep it, it's history.
            row = PayPeriod(location_id=location_id, start_date=start, end_date=end, status="open", history=[])
            db.session.add(row)
            db.session.commit()
        return row

    # ── Lists ────────────────────────────────────────────────────────────────────
    def list(self, *, caller_user_id, location_id, count=6):
        _can(caller_user_id, location_id, MANAGER_ROLES, "Supervisor or above at this store required")
        tz = tzu.location_tz_by_id(location_id)
        today = tzu.local_today(tz)
        rows, day = [], today
        for _ in range(count):
            p = self.period_for(location_id, day)
            rows.append(p)
            day = p.start_date - timedelta(days=1)
        closed_older = (PayPeriod.query.filter(PayPeriod.location_id == location_id, PayPeriod.status == "closed",
                                               PayPeriod.start_date < rows[-1].start_date)
                        .order_by(PayPeriod.start_date.desc()).limit(6).all())
        freq, anchor = self.settings(location_id)
        return {"location_id": location_id, "pay_frequency": freq, "anchor": anchor.isoformat(),
                "today": today.isoformat(),
                "periods": [self._period_dict(p, today) for p in rows + closed_older]}

    def _period_dict(self, p, today=None):
        approvals = TimesheetApproval.query.filter_by(period_id=p.period_id).count()
        return {"period_id": p.period_id, "location_id": p.location_id, "start_date": p.start_date.isoformat(),
                "end_date": p.end_date.isoformat(), "status": p.status,
                "current": bool(today and p.start_date <= today <= p.end_date),
                "ended": bool(today and today > p.end_date), "approved_count": approvals,
                "closed_by": p.closed_by, "closed_at": p.closed_at.isoformat() if p.closed_at else None,
                "history": p.history or []}

    # ── Timesheets ──────────────────────────────────────────────────────────────
    def _people(self, p):
        """Everyone with time or a shift at this store in the period, plus its active staff."""
        tz = tzu.location_tz_by_id(p.location_id)
        lo, _ = tzu.day_bounds(tz, p.start_date)
        _, hi = tzu.day_bounds(tz, p.end_date)
        ids = {e.user_id for e in Employment.query.filter_by(location_id=p.location_id, status="active").all()
               if (e.role.name.lower() if e.role else "") not in OWNER_ROLES}
        ids |= {a.user_id for a in ShiftAssignment.query.join(Shift, Shift.shift_id == ShiftAssignment.shift_id)
                .filter(Shift.location_id == p.location_id, Shift.start_time >= lo, Shift.start_time < hi).all()}
        ids |= {t.user_id for t in self._store_entries_q(p.location_id, lo, hi).all()}
        # Holiday pay payable here, even with no shift (ESA Part X)
        from models import HolidayEntitlement
        ids |= {e.user_id for e in HolidayEntitlement.query.filter(
            HolidayEntitlement.pay_location_id == p.location_id,
            db.or_(HolidayEntitlement.holiday_date.between(p.start_date, p.end_date),
                   HolidayEntitlement.substitute_date.between(p.start_date, p.end_date),
                   HolidayEntitlement.external_pay_date.between(p.start_date, p.end_date))).all()}
        # ... and anyone with a payment still owed from before, however long ago (R11; review Dec 31):
        # it is carried into this period, so they must be on its list or closing would drop it.
        from services.holiday_service import HolidayService
        hs = HolidayService()
        for e in HolidayEntitlement.query.filter(HolidayEntitlement.pay_location_id == p.location_id,
                                                 HolidayEntitlement.holiday_date < p.start_date,
                                                 HolidayEntitlement.user_id.notin_(ids or [0])).all():
            if e.user_id in ids or not any(d < p.start_date for d in hs._unpaid_dates(e, hs._employment_end(e))):
                continue
            if any(pay for it in hs.period_items(p, e.user_id) for pay in it["payable"]):
                ids.add(e.user_id)
        return sorted(ids)

    @staticmethod
    def _store_entries_q(location_id, lo, hi, user_id=None):
        q = (TimeEntry.query.outerjoin(Shift, Shift.shift_id == TimeEntry.shift_id)
             .filter(TimeEntry.clock_in >= lo, TimeEntry.clock_in < hi,
                     db.or_(Shift.location_id == location_id,
                            db.and_(TimeEntry.shift_id.is_(None),
                                    TimeEntry.user_id.in_(db.session.query(Employment.user_id)
                                                          .filter(Employment.location_id == location_id))))))
        if user_id is not None:
            q = q.filter(TimeEntry.user_id == user_id)
        return q.order_by(TimeEntry.clock_in)

    def build_timesheet(self, p, user_id, approving=False):
        loc = p.location_id
        tz = tzu.location_tz_by_id(loc)
        lo, _ = tzu.day_bounds(tz, p.start_date)
        _, hi = tzu.day_bounds(tz, p.end_date)
        emp = _same_company_employment(user_id, loc)
        entries = self._store_entries_q(loc, lo, hi, user_id).all()
        # N2: a punch with no shift belongs to one store only: the employee's (confirmed) primary
        # payroll store for that date. Unconfirmed, it is listed and blocks approval (below).
        from services.holiday_service import shiftless_store
        unassigned = []
        kept = []
        # R10: a punch already in an approved timesheet at another store is paid there, never again here.
        approved_elsewhere = set()
        for ap in (TimesheetApproval.query.join(PayPeriod, PayPeriod.period_id == TimesheetApproval.period_id)
                   .filter(TimesheetApproval.user_id == user_id, PayPeriod.location_id != loc,
                           PayPeriod.start_date <= p.end_date, PayPeriod.end_date >= p.start_date).all()):
            approved_elsewhere |= {r.get("entry_id") for r in (ap.snapshot or {}).get("entries", [])}
        for t in entries:
            if t.entry_id in approved_elsewhere:
                continue
            if t.shift_id is None:
                where, ok = shiftless_store(t)
                if ok and where != loc:
                    continue
                if not ok:
                    unassigned.append(t)
            kept.append(t)
        entries = kept
        entry_ids = {t.entry_id for t in entries}

        # Rules engine per work week overlapping the period (employer-wide hours, ESA weeks)
        policy = compliance.policy_facts(loc)
        overtime_by_entry, findings, versions = {}, [], set()
        if emp:
            ws = work_week_start(p.start_date, policy.week_start_day)
            while ws <= p.end_date:
                res = compliance.evaluate_employee(emp, loc, ws)
                versions.add(f"{res['jurisdiction']} {res['ruleset_version']}")
                for k, v in res["overtime_by_entry"].items():
                    overtime_by_entry[int(k)] = overtime_by_entry.get(int(k), 0) + v
                findings += [f for f in res["findings"]
                             if p.start_date.isoformat() <= f["date"] <= p.end_date.isoformat()]
                ws += timedelta(days=7)

        facts = {f.entry_id: f for f in (compliance.work_facts(user_id, emp.comp_id, lo - timedelta(days=1),
                                                                hi + timedelta(days=1)) if emp else [])}
        from services.holiday_service import HolidayService, entry_pay
        hol = HolidayService()
        if hol.is_ontario(loc):
            for hd, _ in _holidays_between(p.start_date, p.end_date):
                comp_id, users = hol.covered(loc, hd)
                if user_id in users:
                    hol.ensure(comp_id, user_id, hd)
            if emp:   # premium marks depend on holiday decisions just ensured: recompute overtime
                overtime_by_entry = {}
                ws = work_week_start(p.start_date, policy.week_start_day)
                while ws <= p.end_date:
                    res = compliance.evaluate_employee(emp, loc, ws)
                    for k, v in res["overtime_by_entry"].items():
                        overtime_by_entry[int(k)] = overtime_by_entry.get(int(k), 0) + v
                    ws += timedelta(days=7)
        rate = Decimal(emp.hourly_rate) if emp and emp.hourly_rate is not None else None
        money = dict(regular=Decimal(0), overtime=Decimal(0), premium=Decimal(0))
        rows, tot = [], dict(worked=0.0, overtime=0.0, eating=0.0, paid_eating=0.0, rest=0.0, payable=0.0, premium=0.0)
        missing = []
        for t in entries:
            f = facts.get(t.entry_id)
            if t.clock_out is None or f is None:
                missing.append({"entry_id": t.entry_id, "clock_in": tzu.as_aware_utc(t.clock_in).isoformat()})
                continue
            worked = sum((e - s).total_seconds() / 60 for s, e, _ in work_spans(f))
            eating = sum(b.minutes for b in f.breaks if b.kind == "eating")
            paid_eating = sum(b.minutes for b in f.breaks if b.kind == "eating" and b.paid)
            rest = sum(b.minutes for b in f.breaks if b.kind == "rest")
            ot = min(overtime_by_entry.get(t.entry_id, 0.0), worked)
            delta = 0.0
            if t.payable_clock_in is not None or t.payable_clock_out is not None:
                pin = tzu.as_aware_utc(t.payable_clock_in or t.clock_in)
                pout = tzu.as_aware_utc(t.payable_clock_out or t.clock_out)
                delta = ((pout - pin) - (tzu.as_aware_utc(t.clock_out) - tzu.as_aware_utc(t.clock_in))).total_seconds() / 60
            payable = worked + paid_eating + delta
            premium_min = max(worked, worked + delta) if f.premium else 0.0      # R9: never below actual
            if f.premium:
                ot = 0.0
            for k, v in (("worked", worked), ("overtime", ot), ("eating", eating), ("paid_eating", paid_eating),
                         ("rest", rest), ("payable", payable), ("premium", premium_min)):
                tot[k] += v
            pay = entry_pay(t, rate, ot, f.premium, facts=f) if rate is not None else None
            if pay:
                money["regular"] += pay["regular_wages"]
                money["overtime"] += pay["overtime_pay"]
                money["premium"] += pay["premium_pay"]
            rows.append({"entry_id": t.entry_id, "date": tzu.as_aware_utc(t.clock_in).astimezone(tz).date().isoformat(),
                         "clock_in": tzu.as_aware_utc(t.clock_in).isoformat(),
                         "clock_out": tzu.as_aware_utc(t.clock_out).isoformat(),
                         "payable_clock_in": tzu.as_aware_utc(t.payable_clock_in).isoformat() if t.payable_clock_in else None,
                         "payable_clock_out": tzu.as_aware_utc(t.payable_clock_out).isoformat() if t.payable_clock_out else None,
                         "clock_in_source": t.clock_in_source, "clock_out_source": t.clock_out_source,
                         "auto_punched_out": bool(t.auto_punched_out), "worked_hours": _h(worked),
                         "overtime_hours": _h(ot), "eating_minutes": round(eating), "rest_minutes": round(rest),
                         "premium_hours": _h(premium_min), "paid_eating_minutes": round(paid_eating),
                         "actual_minutes": round(worked), "payable_minutes": round(payable),
                         "premium_minutes": round(premium_min),
                         "holiday": _holiday_name(tzu.as_aware_utc(t.clock_in).astimezone(tz).date()),
                         "regular_wages": str(pay["regular_wages"]) if pay else None,
                         "overtime_pay": str(pay["overtime_pay"]) if pay else None,
                         "premium_pay": str(pay["premium_pay"]) if pay else None,
                         "corrected": t.corrected_at is not None})

        corrections = (TimeEntryAudit.query.filter(TimeEntryAudit.entry_id.in_(entry_ids or {-1}),
                                                   TimeEntryAudit.changed_by.isnot(None)).count())
        system_changes = (TimeEntryAudit.query.filter(TimeEntryAudit.entry_id.in_(entry_ids or {-1}),
                                                      TimeEntryAudit.changed_by.is_(None)).count())
        scheduled = sum(max((tzu.as_aware_utc(s.end_time) - tzu.as_aware_utc(s.start_time)).total_seconds() / 60
                            - (s.break_minutes or 0), 0)
                        for s in Shift.query.join(ShiftAssignment, ShiftAssignment.shift_id == Shift.shift_id)
                        .filter(ShiftAssignment.user_id == user_id, Shift.location_id == loc,
                                Shift.status == "published", Shift.start_time >= lo, Shift.start_time < hi).all())
        open_exc = AttendanceException.query.filter(
            AttendanceException.user_id == user_id, AttendanceException.location_id == loc,
            AttendanceException.status.in_(["open", "acknowledged"]), AttendanceException.kind != "break_reminder",
            AttendanceException.occurred_on >= p.start_date, AttendanceException.occurred_on <= p.end_date).count()
        approval = TimesheetApproval.query.filter_by(period_id=p.period_id, user_id=user_id).first()
        unresolved = [f for f in findings if f["severity"] == "exception"]
        # Public holidays (ESA Part X): one evaluation, shared with the review screen and the export.
        holidays = hol.period_items(p, user_id) if emp else []
        holiday_pay = Decimal(0)
        for it in holidays:
            for pay_part in it["payable"]:
                if pay_part["holiday_pay"] and not pay_part["already_paid_in_period"]:
                    holiday_pay += Decimal(pay_part["holiday_pay"])
        blockers = hol.blocking(holidays)
        from models import AppUser
        u = AppUser.query.get(user_id)
        totals = {"regular_pay": str(money["regular"].quantize(Decimal("0.01"))) if rate is not None else None,
                  "overtime_pay": str(money["overtime"].quantize(Decimal("0.01"))) if rate is not None else None,
                  "premium_pay": str(money["premium"].quantize(Decimal("0.01"))) if rate is not None else None,
                  "holiday_pay": str(holiday_pay.quantize(Decimal("0.01"))),
                  "total_pay": (str((money["regular"] + money["overtime"] + money["premium"] + holiday_pay)
                                    .quantize(Decimal("0.01"))) if rate is not None else None),
                  "worked_hours": _h(tot["worked"]), "premium_hours": _h(tot["premium"]),
                  "overtime_hours": _h(tot["overtime"])}
        # R6: what was approved is shown apart from today's recalculation.
        approved_totals = ({k: approval.snapshot.get(k) for k in totals} if approval else None)
        changed = bool(approval and any(approved_totals.get(k) != v for k, v in totals.items()
                                        if approved_totals.get(k) is not None))
        # R4: one server answer for whether this timesheet can be approved now.
        reasons = []
        if approval:
            reasons.append("Already approved")
        if p.status == "closed":
            reasons.append("This pay period is closed")
        if tzu.local_today(tz) <= p.end_date:
            reasons.append(f"The period ends {p.end_date} (store time): this is a preview; final approval opens the day after.")
        if missing:
            reasons.append("A punch has no clock-out")
        for t in unassigned:
            reasons.append(f"The punch on {tzu.as_aware_utc(t.clock_in).astimezone(tz).date()} has no shift and this "
                           "employee works at more than one store: set their primary payroll store so it is paid at "
                           "one store only.")
        reasons += blockers
        return {
            "period_id": p.period_id, "user_id": user_id, "emp_id": emp.emp_id if emp else None,
            "name": (u.display_name or u.username) if u else None, "email": u.user_email if u else None,
            "hourly_rate": str(emp.hourly_rate) if emp and emp.hourly_rate is not None else None,
            "classification": (emp.labor_classification or "standard") if emp else None,
            "scheduled_hours": _h(scheduled), "worked_hours": _h(tot["worked"]),
            "regular_hours": _h(tot["worked"] - tot["overtime"] - tot["premium"]), "overtime_hours": _h(tot["overtime"]),
            "premium_hours": _h(tot["premium"]),
            "regular_pay": str(money["regular"].quantize(Decimal("0.01"))) if rate is not None else None,
            "overtime_pay": str(money["overtime"].quantize(Decimal("0.01"))) if rate is not None else None,
            "premium_pay": str(money["premium"].quantize(Decimal("0.01"))) if rate is not None else None,
            "holiday_pay": str(holiday_pay.quantize(Decimal("0.01"))),
            "total_pay": (str((money["regular"] + money["overtime"] + money["premium"] + holiday_pay).quantize(Decimal("0.01")))
                          if rate is not None else None),
            "holidays": holidays, "holiday_blockers": blockers,
            "can_approve": not reasons, "approval_blockers": reasons,
            "approved_totals": approved_totals, "changed_since_approval": changed,
            "payable_hours": _h(tot["payable"]), "eating_minutes": round(tot["eating"]),
            "paid_eating_minutes": round(tot["paid_eating"]), "unpaid_eating_minutes": round(tot["eating"] - tot["paid_eating"]),
            "rest_break_minutes": round(tot["rest"]), "missing_punches": missing,
            "manager_corrections": corrections, "system_adjustments": system_changes,
            "open_exceptions": open_exc, "compliance_findings": findings,
            "unresolved_compliance": len(unresolved), "entries": rows,
            "rulesets": sorted(versions),
            "approved": approval is not None,
            "approved_by": approval.approved_by if approval else None,
            "approved_at": approval.approved_at.isoformat() if approval else None,
        }

    def get(self, *, caller_user_id, period_id):
        p = self._period(period_id)
        _can(caller_user_id, p.location_id, MANAGER_ROLES, "Supervisor or above at this store required")
        today = tzu.local_today(tzu.location_tz_by_id(p.location_id))
        from services.holiday_service import HolidayService
        HolidayService().ensure_period(p)
        sheets = [self.build_timesheet(p, uid) for uid in self._people(p)]
        sheets = [s for s in sheets if s["entries"] or s["missing_punches"] or s["scheduled_hours"] or s["approved"]
                  or any(it["pays_here"] for it in s["holidays"])]
        summary = {
            "timesheets": len(sheets), "approved": sum(s["approved"] for s in sheets),
            "awaiting_approval": sum(not s["approved"] for s in sheets),
            "with_exceptions": sum(1 for s in sheets if s["open_exceptions"] or s["unresolved_compliance"]),
            "incomplete": sum(1 for s in sheets if s["missing_punches"]),
            "worked_hours": round(sum(s["worked_hours"] for s in sheets), 2),
            "overtime_hours": round(sum(s["overtime_hours"] for s in sheets), 2),
            "holiday_review": sum(1 for s in sheets if s["holiday_blockers"]),
        }
        return {"period": self._period_dict(p, today), "summary": summary, "timesheets": sheets}

    def timesheet(self, *, caller_user_id, period_id, user_id):
        p = self._period(period_id)
        if user_id != caller_user_id:
            _can(caller_user_id, p.location_id, MANAGER_ROLES, "Supervisor or above at this store required")
            _require_employee(user_id, p.location_id)
        elif not Employment.query.filter_by(user_id=user_id, location_id=p.location_id).first():
            raise PermissionError("Not an employee at this store")
        else:
            return {"period": self._period_dict(p), "timesheet": _for_employee(self.build_timesheet(p, user_id))}
        return {"period": self._period_dict(p), "timesheet": self.build_timesheet(p, user_id)}

    def my_timesheet(self, *, user_id, day=None):
        emp = Employment.query.filter_by(user_id=user_id, status="active").order_by(Employment.emp_id).first()
        if not emp or not emp.location_id:
            raise LookupError("No active job found")
        tz = tzu.location_tz_by_id(emp.location_id)
        d = tzu.parse_date(day) if day else tzu.local_today(tz)
        if not d:
            raise ValueError("date must be YYYY-MM-DD")
        p = self.period_for(emp.location_id, d)
        return {"period": self._period_dict(p, tzu.local_today(tz)),
                "timesheet": _for_employee(self.build_timesheet(p, user_id))}

    # ── Approve, close, reopen ───────────────────────────────────────────────────
    def approve(self, *, caller_user_id, period_id, user_id):
        # The period row is locked for the whole approval, so approve, unapprove and close of one
        # period run one at a time (R7). Holiday rows are locked again in freeze().
        p = self._period(period_id, lock=True)
        _can(caller_user_id, p.location_id, APPROVER_ROLES, "Manager or above at this store required")
        if p.status == "closed":
            raise ValueError("This pay period is closed")
        # Owner decision (Dec 28): previews during the period, final approval only after its last day
        # in the store's own time zone.
        if tzu.local_today(tzu.location_tz_by_id(p.location_id)) <= p.end_date:
            raise ValueError(f"This pay period ends {p.end_date} (store time). Final approval opens the day after; "
                             "until then the timesheet is a preview.")
        if user_id == caller_user_id and _role(_employment_at(caller_user_id, p.location_id)) not in OWNER_ROLES:
            raise PermissionError("You can't approve your own timesheet; ask an owner")
        _require_employee(user_id, p.location_id)
        sheet = self.build_timesheet(p, user_id, approving=True)
        if sheet["missing_punches"]:
            raise ValueError("This timesheet has a punch with no clock-out. Correct it before approving.")
        unassigned = [r for r in sheet["approval_blockers"] if "has no shift" in r]
        if unassigned:
            raise ValueError(unassigned[0])
        if sheet["holiday_blockers"]:
            raise ValueError("Public holiday pay needs review before approval: " + " | ".join(sheet["holiday_blockers"]))
        row = TimesheetApproval.query.filter_by(period_id=period_id, user_id=user_id).first()
        if row:
            raise ValueError("Already approved")
        at = tzu.utc_now().replace(tzinfo=None)      # the business clock (also frozen in tests)
        from services.holiday_service import HolidayService
        try:
            # The insert is flushed here, inside the handler: in M7 it was flushed by a query's
            # autoflush inside freeze(), outside this handler, and a duplicate became an HTTP 500.
            db.session.add(TimesheetApproval(period_id=period_id, user_id=user_id, approved_by=caller_user_id,
                                             approved_at=at, snapshot=json.loads(json.dumps(sheet, default=str))))
            db.session.flush()
            HolidayService().freeze(p, user_id, sheet["holidays"], at)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            raise ValueError("Already approved")
        return self.build_timesheet(p, user_id)

    def unapprove(self, *, caller_user_id, period_id, user_id):
        p = self._period(period_id, lock=True)
        _can(caller_user_id, p.location_id, APPROVER_ROLES, "Manager or above at this store required")
        if p.status == "closed":
            raise ValueError("This pay period is closed; reopen it first")
        _require_employee(user_id, p.location_id)
        TimesheetApproval.query.filter_by(period_id=period_id, user_id=user_id).delete()
        from services.holiday_service import HolidayService
        HolidayService().unfreeze(p, user_id)
        db.session.commit()
        return self.build_timesheet(p, user_id)

    def close(self, *, caller_user_id, period_id):
        p = self._period(period_id, lock=True)
        _can(caller_user_id, p.location_id, APPROVER_ROLES, "Manager or above at this store required")
        if p.status == "closed":
            raise ValueError("Already closed")
        today = tzu.local_today(tzu.location_tz_by_id(p.location_id))
        if today <= p.end_date:
            raise ValueError("A pay period can only be closed after its last day")
        # Every covered person's holidays exist before the check, whether or not anyone opened them
        # (a GM or owner with no shifts is not in the staff list otherwise).
        from services.holiday_service import HolidayService
        HolidayService().ensure_period(p)
        sheets = [self.build_timesheet(p, uid) for uid in self._people(p)]
        # Holiday pay owed with no shift counts too: it must never silently miss the export.
        waiting = [s["name"] for s in sheets
                   if (s["entries"] or s["missing_punches"] or s.get("holiday_blockers")
                       or any(pp for it in s.get("holidays", []) if it.get("pays_here") for pp in it["payable"]))
                   and not s["approved"]]
        if waiting:
            raise ValueError(f"Approve every timesheet first: {', '.join(n or '?' for n in waiting)}")
        # R7 + R11: every approved timesheet is revalidated against what was approved: all money and
        # hours, and any blocker that appeared since (an open punch, a holiday question). A change
        # goes through unapprove and approve again; nothing is closed on numbers nobody signed.
        fields = (("regular_pay", "regular pay", "$"), ("overtime_pay", "overtime pay", "$"),
                  ("premium_pay", "premium pay", "$"), ("holiday_pay", "holiday pay", "$"),
                  ("total_pay", "total pay", "$"), ("worked_hours", "worked hours", ""),
                  ("regular_hours", "regular hours", ""), ("payable_hours", "payable hours", ""),
                  ("overtime_hours", "overtime hours", ""), ("premium_hours", "premium hours", ""))
        changed, blocked = [], []
        for s in sheets:
            if not s["approved"]:
                continue
            a = TimesheetApproval.query.filter_by(period_id=p.period_id, user_id=s["user_id"]).first()
            for key, label, unit in fields:
                before, now_ = a.snapshot.get(key), s.get(key)
                if before is None or now_ is None:
                    continue                                    # approved before the field existed
                if Decimal(str(before)) != Decimal(str(now_)):
                    changed.append(f"{s['name']} ({label} approved {unit}{before}, now {unit}{now_})")
            # Review P09: equal totals can hide a swapped component; compare each holiday payment.
            if "holidays" in (a.snapshot or {}) and _holiday_parts(a.snapshot) != _holiday_parts(s):
                changed.append(f"{s['name']} (holiday payments approved {_holiday_parts(a.snapshot) or 'none'}, "
                               f"now {_holiday_parts(s) or 'none'})")
            issues = [b for b in s.get("approval_blockers", []) if b != "Already approved"]
            if s["missing_punches"] or issues:
                blocked.append(f"{s['name']}: {(issues or ['a punch has no clock-out'])[0]}")
        if changed:
            raise ValueError("These timesheets changed after approval: " + "; ".join(changed) +
                             ". Unapprove and approve those timesheets again before closing.")
        if blocked:
            raise ValueError("Resolve what appeared after approval before closing: " + "; ".join(blocked))
        p.status, p.closed_by, p.closed_at = "closed", caller_user_id, datetime.utcnow()
        p.history = (p.history or []) + [{"action": "closed", "by": caller_user_id, "at": p.closed_at.isoformat()}]
        db.session.commit()
        return self._period_dict(p, today)

    def reopen(self, *, caller_user_id, period_id, reason):
        p = self._period(period_id, lock=True)
        _can(caller_user_id, p.location_id, OWNER_ROLES, "Only an owner or general manager can reopen a pay period")
        if p.status != "closed":
            raise ValueError("This pay period isn't closed")
        reason = (reason or "").strip()
        if len(reason) < 3:
            raise ValueError("Give a reason for reopening (it's kept in the history)")
        p.status, p.closed_by, p.closed_at = "open", None, None
        p.history = (p.history or []) + [{"action": "reopened", "by": caller_user_id,
                                          "at": datetime.utcnow().isoformat(), "reason": reason[:500]}]
        db.session.commit()
        return self._period_dict(p, tzu.local_today(tzu.location_tz_by_id(p.location_id)))

    # ── Export ──────────────────────────────────────────────────────────────────
    COLUMNS = ["employee_id", "emp_id", "name", "email", "store", "period_start", "period_end", "hourly_rate",
               "regular_hours", "overtime_hours", "worked_hours", "payable_hours", "scheduled_hours",
               "premium_hours", "regular_pay", "overtime_pay", "premium_pay", "holiday_pay", "total_pay", "holiday_detail",
               "paid_eating_minutes", "unpaid_eating_minutes", "rest_break_minutes", "manager_corrections",
               "system_adjustments", "approved_by", "approved_at", "rulesets"]

    def export_csv(self, *, caller_user_id, period_id):
        p = self._period(period_id)
        _can(caller_user_id, p.location_id, APPROVER_ROLES, "Manager or above at this store required")
        if p.status != "closed":
            raise ValueError("Close the pay period before exporting (the export uses approved timesheets)")
        from models import Location
        store = Location.query.get(p.location_id).loc_name
        rows, obligations = [], []
        for a in TimesheetApproval.query.filter_by(period_id=period_id).order_by(TimesheetApproval.user_id).all():
            s = a.snapshot
            rows.append({**s, "employee_id": s["user_id"], "store": store, "period_start": p.start_date.isoformat(),
                         "period_end": p.end_date.isoformat(), "approved_by": a.approved_by,
                         "approved_at": a.approved_at.isoformat(), "rulesets": "; ".join(s.get("rulesets", [])),
                         "holiday_detail": _holiday_detail(s)})
            obligations += [{"obligation_id": oid, "user_id": s["user_id"], "amount": amt}
                            for oid, amt in _holiday_parts(s)]
        body = json.dumps([[str(r.get(c, "")) for c in self.COLUMNS] for r in rows])
        body_sha = hashlib.sha256(body.encode()).hexdigest()
        # Review P01: each export is kept as issued. The same content returns the same file; a
        # different one (after a reopen) is the next version, replaces the earlier one and says
        # how each employee's total changed, so it is imported as a replacement, not a second pay.
        db.session.refresh(p)
        p = self._period(period_id, lock=True)
        latest = (PayrollExport.query.filter_by(period_id=period_id).order_by(PayrollExport.version.desc()).first())
        if latest and latest.body_sha256 == body_sha:
            db.session.commit()
            return latest.content, latest.filename
        prev = {}
        if latest:
            prev = {r["employee_id"]: r for r in csv.DictReader(io.StringIO(latest.content))}
        version = (latest.version + 1) if latest else 1
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(self.COLUMNS + self.VERSION_COLUMNS)
        for r in rows:
            old = prev.get(str(r["employee_id"]))
            change = ""
            if latest:
                before = Decimal(old["total_pay"]) if old and old.get("total_pay") not in (None, "") else Decimal("0")
                now_ = Decimal(str(r.get("total_pay"))) if r.get("total_pay") not in (None, "") else Decimal("0")
                change = str((now_ - before).quantize(Decimal("0.01")))
            w.writerow([_csv_safe(r.get(c, "")) for c in self.COLUMNS] +
                       [version, latest.version if latest else "", change])
        for emp_id, old in prev.items():           # in the earlier file, not in this one: reversed
            if not any(str(r["employee_id"]) == emp_id for r in rows):
                w.writerow([_csv_safe(old.get(c, "")) if c in ("employee_id", "emp_id", "name", "email", "store",
                                                              "period_start", "period_end") else ""
                            for c in self.COLUMNS] +
                           [version, latest.version, str(-Decimal(old.get("total_pay") or "0"))])
        content = buf.getvalue()
        name = f"payroll_{store.replace(' ', '_')}_{p.start_date}_{p.end_date}_v{version}.csv"
        db.session.add(PayrollExport(period_id=period_id, version=version, replaces_id=latest.export_id if latest else None,
                                     filename=name, body_sha256=body_sha,
                                     sha256=hashlib.sha256(content.encode()).hexdigest(), content=content,
                                     obligations=obligations, created_by=caller_user_id, created_at=datetime.utcnow()))
        db.session.commit()
        return content, name

    VERSION_COLUMNS = ["export_version", "replaces_version", "change_vs_previous_export"]

    def exports(self, *, caller_user_id, period_id):
        """Every export of this period, newest first, with checksums (review P01/M06)."""
        p = self._period(period_id)
        _can(caller_user_id, p.location_id, APPROVER_ROLES, "Manager or above at this store required")
        return {"period_id": period_id, "exports": [
            {"version": e.version, "filename": e.filename, "sha256": e.sha256, "created_by": e.created_by,
             "created_at": e.created_at.isoformat(), "replaces_version":
             PayrollExport.query.get(e.replaces_id).version if e.replaces_id else None,
             "holiday_obligations": e.obligations}
            for e in PayrollExport.query.filter_by(period_id=period_id).order_by(PayrollExport.version.desc()).all()]}

    # ── Guards and reminders ─────────────────────────────────────────────────────
    @staticmethod
    def closed_at(location_id, when) -> bool:
        """True when the moment `when` falls on a day of a closed pay period of this store."""
        if not location_id or when is None:
            return False
        d = tzu.as_aware_utc(when).astimezone(tzu.location_tz_by_id(location_id)).date()
        return PayPeriod.query.filter(PayPeriod.location_id == location_id, PayPeriod.status == "closed",
                                      PayPeriod.start_date <= d, PayPeriod.end_date >= d).first() is not None

    @staticmethod
    def is_locked(entry: TimeEntry) -> bool:
        """True when the entry falls in a closed pay period of its store."""
        from services.attendance_service import entry_location
        return PayPeriodService.closed_at(entry_location(entry), entry.clock_in)

    @staticmethod
    def withdraw_approval(entry: TimeEntry, by_user_id, why):
        """A correction to time in an approved (not yet closed) timesheet withdraws that approval,
        so the numbers a manager signed off are never silently different from the record. The
        frozen snapshot is dropped with it; the period history keeps who, when and why."""
        from services.attendance_service import entry_location
        loc = entry_location(entry)
        if not loc:
            return False
        d = tzu.as_aware_utc(entry.clock_in).astimezone(tzu.location_tz_by_id(loc)).date()
        p = PayPeriod.query.filter(PayPeriod.location_id == loc, PayPeriod.status == "open",
                                   PayPeriod.start_date <= d, PayPeriod.end_date >= d).first()
        if not p:
            return False
        row = TimesheetApproval.query.filter_by(period_id=p.period_id, user_id=entry.user_id).first()
        if not row:
            return False
        db.session.delete(row)
        from services.holiday_service import HolidayService
        HolidayService().unfreeze(p, entry.user_id, why=why)       # R7: release what that approval locked
        p.history = (p.history or []) + [{"action": "approval_withdrawn", "user_id": entry.user_id, "by": by_user_id,
                                          "entry_id": entry.entry_id, "reason": why,
                                          "at": datetime.utcnow().isoformat()}]
        return True

    def reminders(self, now=None):
        """Once per period: the day before it ends, and once it has ended with timesheets waiting.
        Called from the attendance sweep (every minute); idempotent through the period's history."""
        from services.attendance_service import notif
        sent = []
        for (pid,) in db.session.query(PayPeriod.period_id).filter_by(status="open").all():
            # Lock the row: a second sweep running at the same time skips it instead of sending twice.
            p = (PayPeriod.query.filter_by(period_id=pid, status="open")
                 .with_for_update(skip_locked=True).first())
            if p is None:
                continue
            tz = tzu.location_tz_by_id(p.location_id)
            today = (tzu.as_aware_utc(now).astimezone(tz).date() if now else tzu.local_today(tz))
            hist = p.history or []
            done = {h.get("action") for h in hist}
            action = None
            if today > p.end_date and "ended_notified" not in done:
                if (today - p.end_date).days > REMINDER_LOOKBACK_DAYS:
                    # An old period (e.g. first sweep after install): mark it, don't alert.
                    p.history = hist + [{"action": "ended_notified", "at": datetime.utcnow().isoformat(),
                                         "skipped": "older than reminder window"}]
                    db.session.commit()
                    continue
                action, title = "ended_notified", "Timesheets to approve"
                body = f"The pay period {p.start_date:%b %d} – {p.end_date:%b %d} has ended. Review and approve timesheets, then close it."
            elif today == p.end_date and "closing_notified" not in done:
                action, title = "closing_notified", "Pay period ends today"
                body = f"The pay period {p.start_date:%b %d} – {p.end_date:%b %d} ends today. Check for missing punches."
            if not action:
                continue
            p.history = hist + [{"action": action, "at": datetime.utcnow().isoformat()}]
            db.session.commit()
            for e in Employment.query.filter_by(location_id=p.location_id, status="active").all():
                if e.role and e.role.name.lower() in APPROVER_ROLES:
                    notif.create(user_id=e.user_id, notif_type="pay_period", title=title, body=body,
                                 data={"period_id": p.period_id, "location_id": p.location_id})
            sent.append((action, p.period_id))
        db.session.commit()   # release any row locks still held
        return sent

    @staticmethod
    def _period(period_id, lock=False):
        q = PayPeriod.query.filter_by(period_id=period_id)
        if lock:
            q = q.with_for_update()
        p = q.first()
        if not p:
            raise LookupError("Pay period not found")
        return p


def _holiday_parts(snapshot):
    """The holiday payments in a timesheet (approved snapshot or rebuilt), by obligation id."""
    out = []
    for it in snapshot.get("holidays") or []:
        for pay in it.get("payable") or []:
            if pay.get("already_paid_in_period"):
                continue
            oid = pay.get("obligation_id") or f"{it.get('ent_id')}:{pay.get('part')}"
            out.append((oid, pay.get("holiday_pay")))
    return sorted(out)


def _for_employee(sheet):
    """An employee's own timesheet (R8): their pay, without reviewers' notes, evidence, history,
    payroll references or blocker texts about holiday decisions."""
    from services.holiday_service import staff_view
    out = dict(sheet)
    out["holidays"] = staff_view(sheet.get("holidays"))
    out["holiday_review"] = bool(sheet.get("holiday_blockers"))
    out.pop("holiday_blockers", None)
    out["approval_blockers"] = [] if sheet.get("can_approve") else ["Your manager is reviewing this timesheet."]
    return out


def _csv_safe(v):
    """Spreadsheet formula injection guard for names and emails."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@") and not _is_number(s) else s


def _is_number(s):
    try:
        float(s)
        return True
    except ValueError:
        return False
