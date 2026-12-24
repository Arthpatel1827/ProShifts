"""Ontario public holiday pay (ESA Part X, M7): one server-side calculation.

Three separately testable layers:
  facts      what a reviewer established (stored on HolidayEntitlement.facts) plus the evidence
             computed here (hours on the holiday, the last-and-first check);
  decision   rules.holidays.decide(): which path applies and what is owed (pure);
  money      lookback(): regular wages + vacation pay in the four work weeks before, / 20.

The same evaluation feeds the manager review (/compliance/holidays), the pay-period timesheet,
the approval snapshot and the payroll CSV. Never fabricates a zero or a final amount: missing
history, unknown vacation-pay method or unclear facts make the item `needs_review`.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy.exc import IntegrityError

from extensions import db
from models import (AppUser, Employment, HolidayEarningsRecord, HolidayEntitlement, LaborPolicy, Location,
                    PayPeriod, Shift, ShiftAssignment, TimeEntry, TimeOffRequest, TimesheetApproval)
from rules import holidays as H
from rules.engine import work_spans
from services.compliance_service import ComplianceService, _employment_at, _role, assert_can_change, assert_can_view
from utils import timezones as tzu
from utils.roles import APPROVER_ROLES, OWNER_ROLES

compliance = ComplianceService()
ZERO = Decimal("0")
FACT_KEYS = ("ordinary_working_day", "on_vacation", "leave_or_layoff", "part_x_exempt", "exemption_basis",
             "room_and_board", "work_arrangement", "work_agreement_date", "work_agreement_ref", "compensation",
             "premium_agreement_date", "premium_agreement_ref", "pay_instead_agreement_date",
             "pay_instead_agreement_ref", "qualification", "holiday_work", "note")
DATE_FACTS = ("work_agreement_date", "premium_agreement_date", "pay_instead_agreement_date")
CHOICES = {"work_arrangement": ("none", "required", "agreed"), "compensation": ("premium", "substitute", None),
           "qualification": ("met", "reasonable_cause", "failed", None),
           "holiday_work": ("completed", "reasonable_cause", "no_reasonable_cause", None)}
VACATION_METHODS = ("each_pay", "when_taken")


def _d(v):
    return v.isoformat() if isinstance(v, (date, datetime)) else v


def _money(x):
    return None if x is None else str(H.money(x))


def _fingerprint(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _parse_facts(ent):
    f = dict(ent.facts or {})
    for k in DATE_FACTS:
        if f.get(k):
            f[k] = tzu.parse_date(f[k])
    return f


def store_tz(loc_id):
    return tzu.location_tz_by_id(loc_id)


def entry_store(t: TimeEntry):
    if t.shift and t.shift.location_id:
        return t.shift.location_id
    emp = Employment.query.filter_by(user_id=t.user_id, status="active").order_by(Employment.emp_id).first()
    return emp.location_id if emp else None


def local_day(t: TimeEntry, loc_id=None):
    """The day an entry belongs to: its start day in the store's time (Ministry policy, Part I:
    an overnight shift belongs to the calendar day on which it began)."""
    loc_id = loc_id or entry_store(t)
    return tzu.as_aware_utc(t.clock_in).astimezone(store_tz(loc_id)).date()


class HolidayService:
    # ── Who, where ────────────────────────────────────────────────────────────────────────────
    @staticmethod
    def is_ontario(loc_id):
        row = LaborPolicy.query.get(loc_id)
        return (row.jurisdiction if row else "CA-ON") == "CA-ON"

    @staticmethod
    def pay_location(user_id, comp_id):
        """The store whose pay period carries this employee's holiday pay: their earliest active
        job at this employer. Recorded on the entitlement so it never moves."""
        emp = (Employment.query.filter(Employment.user_id == user_id, Employment.comp_id == comp_id,
                                       Employment.location_id.isnot(None))
               .order_by(Employment.status != "active", Employment.emp_id).first())
        return emp.location_id if emp else None

    def ensure(self, comp_id, user_id, holiday: date):
        """The entitlement row, created once. Safe under concurrent requests (unique constraint)."""
        ent = HolidayEntitlement.query.filter_by(comp_id=comp_id, user_id=user_id, holiday_date=holiday).first()
        if ent:
            return ent
        loc = self.pay_location(user_id, comp_id)
        if loc is None:
            return None
        ent = HolidayEntitlement(comp_id=comp_id, user_id=user_id, pay_location_id=loc, holiday_date=holiday,
                                 holiday_name=H.holiday_name(holiday) or "Public holiday", facts={}, history=[])
        try:
            with db.session.begin_nested():
                db.session.add(ent)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            ent = HolidayEntitlement.query.filter_by(comp_id=comp_id, user_id=user_id, holiday_date=holiday).first()
        return ent

    def covered(self, location_id, holiday: date):
        """Everyone with a job at this store on the holiday (part-time, new and those with no shift
        included), plus anyone who worked the holiday here. Owners included: they may be employees."""
        loc = Location.query.get(location_id)
        # Same people as the store's timesheets: staff with a job here that day (owners and GMs only
        # when they worked the holiday here, as on timesheets).
        users = {e.user_id for e in Employment.query.filter(Employment.location_id == location_id).all()
                 if (e.start_date or date.min) <= holiday and (e.end_date is None or e.end_date >= holiday)
                 and (e.status == "active" or (e.end_date and e.end_date >= holiday))
                 and (e.role.name.lower() if e.role else "") not in OWNER_ROLES}
        tz = store_tz(location_id)
        lo, hi = tzu.day_bounds(tz, holiday)
        for t in TimeEntry.query.filter(TimeEntry.clock_in >= lo, TimeEntry.clock_in < hi).all():
            if entry_store(t) == location_id:
                users.add(t.user_id)
        return loc.comp_id, sorted(users)

    def ensure_period(self, p: PayPeriod):
        """Entitlement rows for every holiday in the period, for everyone covered at this store."""
        if not self.is_ontario(p.location_id):
            return []
        out = []
        for hd, _ in H.holidays_between(p.start_date, p.end_date):
            comp_id, users = self.covered(p.location_id, hd)
            for uid in users:
                ent = self.ensure(comp_id, uid, hd)
                if ent:
                    out.append(ent)
        return out

    # ── Evidence ──────────────────────────────────────────────────────────────────────────────
    def _company_entries(self, comp_id, user_id, lo_day: date, hi_day: date):
        """Entries of this employer whose store-local start day is in [lo_day, hi_day]."""
        lo = datetime.combine(lo_day - timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
        hi = datetime.combine(hi_day + timedelta(days=2), datetime.min.time(), tzinfo=timezone.utc)
        out = []
        for t in TimeEntry.query.filter(TimeEntry.user_id == user_id, TimeEntry.clock_in >= lo,
                                        TimeEntry.clock_in < hi).order_by(TimeEntry.clock_in).all():
            loc = entry_store(t)
            if loc is None or Location.query.get(loc).comp_id != comp_id:
                continue
            d = local_day(t, loc)
            if lo_day <= d <= hi_day:
                out.append((t, loc, d))
        return out

    def _company_shifts(self, comp_id, user_id, lo_day, hi_day):
        lo = datetime.combine(lo_day - timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
        hi = datetime.combine(hi_day + timedelta(days=2), datetime.min.time(), tzinfo=timezone.utc)
        rows = (Shift.query.join(ShiftAssignment, ShiftAssignment.shift_id == Shift.shift_id)
                .join(Location, Location.loc_id == Shift.location_id)
                .filter(ShiftAssignment.user_id == user_id, Location.comp_id == comp_id,
                        Shift.status == "published", Shift.start_time >= lo, Shift.start_time < hi).all())
        out = []
        for s in rows:
            d = tzu.as_aware_utc(s.start_time).astimezone(store_tz(s.location_id)).date()
            if lo_day <= d <= hi_day:
                out.append((s, d))
        return out

    @staticmethod
    def _work_minutes(t: TimeEntry):
        facts = {f.entry_id: f for f in compliance.work_facts(
            t.user_id, Location.query.get(entry_store(t)).comp_id,
            tzu.as_aware_utc(t.clock_in) - timedelta(minutes=1),
            tzu.as_aware_utc(t.clock_out or t.clock_in) + timedelta(minutes=1), mark_premium=False)}
        f = facts.get(t.entry_id)
        return sum((e - s).total_seconds() / 60 for s, e, _ in work_spans(f)) if f else 0.0

    def _day_check(self, comp_id, user_id, day, shifts, now):
        """Did the employee work all of their regularly scheduled day? met | pending | unclear."""
        off = TimeOffRequest.query.filter(TimeOffRequest.user_id == user_id, TimeOffRequest.comp_id == comp_id,
                                          TimeOffRequest.status == "approved", TimeOffRequest.start_date <= day,
                                          TimeOffRequest.end_date >= day).first()
        if off:
            return "met", "approved time off (excused)"
        if any(tzu.as_aware_utc(s.end_time) > now for s in shifts):
            return "pending", "not happened yet"
        entries = self._company_entries(comp_id, user_id, day, day)
        if any(t.clock_out is None for t, _, _ in entries):
            return "unclear", "a punch has no clock-out"
        need = sum(max((tzu.as_aware_utc(s.end_time) - tzu.as_aware_utc(s.start_time)).total_seconds() / 60
                       - (s.break_minutes or 0), 0) for s in shifts)
        got = sum(self._work_minutes(t) for t, _, _ in entries)
        if not entries:
            return "unclear", "no punches recorded"
        if got + 15 >= need:
            return "met", f"worked {got / 60:.2f} of {need / 60:.2f} scheduled hours"
        return "unclear", f"worked {got / 60:.2f} of {need / 60:.2f} scheduled hours"

    def evidence(self, ent: HolidayEntitlement, now=None):
        now = now or tzu.utc_now()
        hd = ent.holiday_date
        on_day = self._company_entries(ent.comp_id, ent.user_id, hd, hd)
        worked = sum(self._work_minutes(t) for t, _, _ in on_day if t.clock_out is not None)
        open_on_day = [t.entry_id for t, _, _ in on_day if t.clock_out is None]
        shifts_on_day = self._company_shifts(ent.comp_id, ent.user_id, hd, hd)
        scheduled = sum(max((tzu.as_aware_utc(s.end_time) - tzu.as_aware_utc(s.start_time)).total_seconds() / 60
                            - (s.break_minutes or 0), 0) for s, _ in shifts_on_day)
        around = self._company_shifts(ent.comp_id, ent.user_id, hd - timedelta(days=35), hd + timedelta(days=35))
        before = sorted({d for _, d in around if d < hd})
        after = sorted({d for _, d in around if d > hd})
        last_first, detail = "none", {}
        if before and after:
            lb, fa = before[-1], after[0]
            r1 = self._day_check(ent.comp_id, ent.user_id, lb, [s for s, d in around if d == lb], now)
            r2 = self._day_check(ent.comp_id, ent.user_id, fa, [s for s, d in around if d == fa], now)
            detail = {"last_before": lb.isoformat(), "last_before_result": r1[0], "last_before_note": r1[1],
                      "first_after": fa.isoformat(), "first_after_result": r2[0], "first_after_note": r2[1]}
            states = {r1[0], r2[0]}
            last_first = "met" if states == {"met"} else ("unclear" if "unclear" in states else "pending")
        elif before or after:
            last_first = "unclear"
            detail = {"last_before": before[-1].isoformat() if before else None,
                      "first_after": after[0].isoformat() if after else None}
        # Ordinary-working-day suggestion from the four weeks before (a suggestion only).
        same_weekday = 0
        for k in range(1, 5):
            d = hd - timedelta(weeks=k)
            if self._company_entries(ent.comp_id, ent.user_id, d, d) or self._company_shifts(ent.comp_id, ent.user_id, d, d):
                same_weekday += 1
        return {"worked_minutes_on_holiday": round(worked, 2), "scheduled_minutes_on_holiday": round(scheduled, 2),
                "open_entries_on_holiday": open_on_day, "last_first": last_first, "last_first_detail": detail,
                "same_weekday_last_4_weeks": same_weekday,
                "suggested_ordinary_working_day": same_weekday >= 2 or scheduled > 0}

    # ── Money: the lookback ───────────────────────────────────────────────────────────────────
    def _history_start(self, comp_id, user_id):
        locs = {e.location_id for e in Employment.query.filter_by(user_id=user_id, comp_id=comp_id).all() if e.location_id}
        starts = []
        for loc in locs:
            row = LaborPolicy.query.get(loc)
            if not row or not row.holiday_history_start:
                return None
            starts.append(row.holiday_history_start)
        return max(starts) if starts else None

    @staticmethod
    def _snapshot_row(entry_id, loc_id, day, user_id):
        p = PayPeriod.query.filter(PayPeriod.location_id == loc_id, PayPeriod.start_date <= day,
                                   PayPeriod.end_date >= day).first()
        if not p:
            return None, None
        a = TimesheetApproval.query.filter_by(period_id=p.period_id, user_id=user_id).first()
        if not a:
            return p, None
        for r in a.snapshot.get("entries", []):
            if r.get("entry_id") == entry_id:
                return p, (r, a.snapshot)
        return p, ({}, a.snapshot)

    def lookback(self, comp_id, user_id, anchor: date, week_start_day: int, approving=None, now=None, _depth=0):
        """Regular wages earned + vacation pay payable in the four work weeks before the work week
        containing `anchor`. Returns the amount only when every day is accounted for.

        approving: (location_id, start, end, user_id) of the timesheet being approved right now, so
        its own still-unapproved days count as final (they are frozen in the same act)."""
        lo, hi = H.lookback_window(anchor, week_start_day)
        days = [lo + timedelta(days=i) for i in range((hi - lo).days + 1)]
        today = (now or tzu.utc_now()).date()
        if hi >= today:
            return {"window_start": lo.isoformat(), "window_end": hi.isoformat(), "status": "future",
                    "amount": None, "regular_wages": None, "vacation_pay": None, "issues": [], "preview_days": [],
                    "sources": [], "formula": None, "fingerprint": None,
                    "note": f"The lookback weeks end {hi}; the amount is known after that."}
        issues, preview, sources = [], [], []
        emps = Employment.query.filter_by(user_id=user_id, comp_id=comp_id).all()
        if not emps:
            return {"window_start": lo.isoformat(), "window_end": hi.isoformat(), "status": "incomplete",
                    "issues": ["No job at this employer."]}
        hire = min(e.start_date for e in emps if e.start_date) if any(e.start_date for e in emps) else None
        history_start = self._history_start(comp_id, user_id)
        recs = HolidayEarningsRecord.query.filter(HolidayEarningsRecord.comp_id == comp_id,
                                                  HolidayEarningsRecord.user_id == user_id,
                                                  HolidayEarningsRecord.voided_at.is_(None),
                                                  HolidayEarningsRecord.start_date <= hi,
                                                  HolidayEarningsRecord.end_date >= lo).all()
        regular, vacation = ZERO, ZERO
        covered = set()
        vac_covered = set()
        for r in recs:
            if r.start_date < lo or r.end_date > hi:
                issues.append(f"Verified record {r.external_reference} ({r.start_date}–{r.end_date}) crosses the "
                              f"lookback window {lo}–{hi}. Enter records by work week so they can be counted exactly.")
                continue
            span = {r.start_date + timedelta(days=i) for i in range((r.end_date - r.start_date).days + 1)}
            if r.kind == "earnings":
                regular += Decimal(r.regular_wages or 0)
                vacation += Decimal(r.vacation_pay or 0)
                covered |= span
                vac_covered |= span
                sources.append({"kind": "verified record", "reference": r.external_reference,
                                "dates": f"{r.start_date}–{r.end_date}", "regular_wages": _money(r.regular_wages),
                                "vacation_pay": _money(r.vacation_pay)})
            else:
                vacation += Decimal(r.vacation_pay or 0)
                vac_covered |= span
                sources.append({"kind": "verified vacation pay", "reference": r.external_reference,
                                "dates": f"{r.start_date}–{r.end_date}", "vacation_pay": _money(r.vacation_pay)})

        missing_days, own_days, before_hire = [], [], []
        for d in days:
            if d in covered:
                continue
            if hire and d < hire:
                before_hire.append(d)
            elif history_start is None or d < history_start:
                missing_days.append(d)
            else:
                own_days.append(d)
        if missing_days:
            why = ("the store hasn't set the date ProShifts' records start" if history_start is None
                   else f"ProShifts' records start {history_start}")
            issues.append(f"No verified earnings for {missing_days[0]}–{missing_days[-1]} ({why}). Record the "
                          "pre-pilot regular wages and vacation pay with the payroll reference.")

        # ProShifts' own days: approved snapshots first, live (preview) otherwise.
        own_regular, gross_for_vacation = ZERO, ZERO
        entries = [x for x in self._company_entries(comp_id, user_id, lo, hi) if x[2] in set(own_days)]
        live_weeks = {}
        for t, loc, d in entries:
            if t.clock_out is None:
                issues.append(f"Entry on {d} has no clock-out; its wages can't be counted yet.")
                continue
            p, snap = self._snapshot_row(t.entry_id, loc, d, user_id)
            row, sheet = (snap if snap else (None, None))
            in_this_approval = bool(approving and approving[0] == loc and approving[3] == user_id
                                    and approving[1] <= d <= approving[2])
            if row and "regular_wages" in row:
                reg, ot_pay, prem = Decimal(row["regular_wages"]), Decimal(row.get("overtime_pay") or 0), Decimal(row.get("premium_pay") or 0)
                src = f"approved timesheet {p.start_date}–{p.end_date}"
            else:
                rate = self._rate(user_id, comp_id, loc)
                if rate is None:
                    issues.append(f"No hourly rate for the store worked on {d}.")
                    continue
                ws = H.week_start_of(d, week_start_day)
                if (loc, ws) not in live_weeks:
                    live_weeks[(loc, ws)] = self._week_overtime(user_id, comp_id, loc, ws)
                ot_by_entry, prem_ids = live_weeks[(loc, ws)]
                pay = entry_pay(t, rate, ot_by_entry.get(t.entry_id, 0.0), t.entry_id in prem_ids)
                reg, ot_pay, prem = pay["regular_wages"], pay["overtime_pay"], pay["premium_pay"]
                if row is not None and sheet is not None:
                    src = f"approved timesheet {p.start_date}–{p.end_date} (recomputed)"
                elif in_this_approval:
                    src = "this timesheet (approved together)"
                else:
                    src = "live, not yet approved"
                    preview.append(d.isoformat())
            own_regular += reg
            gross_for_vacation += reg + ot_pay + prem
            sources.append({"kind": src, "date": d.isoformat(), "entry_id": t.entry_id, "regular_wages": _money(reg)})
        regular += own_regular

        # Vacation pay for ProShifts' own days, respecting how it is paid (ESA s. 36).
        own_need_vac = [d for d in own_days if d not in vac_covered]
        if own_need_vac:
            methods = {(e.vacation_pay_method, e.vacation_pay_percent) for e in emps if e.vacation_pay_method}
            if not methods:
                issues.append("How this employee's vacation pay is paid isn't recorded (each pay, or when vacation "
                              "is taken). Set it on the employee before holiday pay can be final.")
            elif len({m[0] for m in methods}) > 1 or len({m[1] for m in methods}) > 1:
                issues.append("This employee's jobs at this employer record different vacation-pay methods. Make them match.")
            else:
                method, pct = methods.pop()
                if method == "each_pay":
                    if pct is None:
                        issues.append("Vacation pay is paid each pay, but the percentage isn't recorded.")
                    else:
                        hol, hol_issues, hol_preview = self._holiday_pay_in_window(comp_id, user_id, lo, hi, now, _depth)
                        issues += hol_issues
                        preview += hol_preview
                        v = H.money((gross_for_vacation + hol) * Decimal(pct) / Decimal(100))
                        vacation += v
                        sources.append({"kind": f"vacation pay {pct}% paid each pay", "vacation_pay": _money(v)})
                else:
                    issues.append(f"Vacation pay is paid when vacation is taken: record the vacation pay payable for "
                                  f"{own_need_vac[0]}–{own_need_vac[-1]} (or $0.00) with its payroll reference.")
        status = "incomplete" if issues else ("preview" if preview else "final")
        amount = H.public_holiday_pay(regular, vacation) if not issues else None
        inputs = {"window": [lo.isoformat(), hi.isoformat()], "regular": str(H.money(regular)),
                  "vacation": str(H.money(vacation)), "sources": sources}
        return {"window_start": lo.isoformat(), "window_end": hi.isoformat(), "status": status,
                "regular_wages": _money(regular), "vacation_pay": _money(vacation),
                "amount": _money(amount), "issues": issues, "preview_days": preview,
                "verified_zero_days": len(before_hire), "sources": sources,
                "formula": (f"(${H.money(regular)} + ${H.money(vacation)}) / 20 = ${amount}" if amount is not None else None),
                "fingerprint": _fingerprint(inputs)}

    @staticmethod
    def _rate(user_id, comp_id, loc):
        e = Employment.query.filter_by(user_id=user_id, comp_id=comp_id, location_id=loc).first()
        return Decimal(e.hourly_rate) if e and e.hourly_rate is not None else None

    def _week_overtime(self, user_id, comp_id, loc, ws):
        emp = Employment.query.filter_by(user_id=user_id, comp_id=comp_id, location_id=loc).first() or \
            Employment.query.filter_by(user_id=user_id, comp_id=comp_id).first()
        res = compliance.evaluate_employee(emp, loc, ws)
        tz = store_tz(loc)
        lo, hi = tzu.day_bounds(tz, ws)[0], tzu.day_bounds(tz, ws + timedelta(days=6))[1]
        prem = {f.entry_id for f in compliance.work_facts(user_id, comp_id, lo, hi) if f.premium}
        return {int(k): v for k, v in res["overtime_by_entry"].items()}, prem

    def _holiday_pay_in_window(self, comp_id, user_id, lo, hi, now, depth):
        """Public holiday pay payable in [lo, hi] (vacation pay paid each pay is also owed on it).
        Frozen amounts first; otherwise the current calculation (preview); undecided -> review."""
        total, issues, preview = ZERO, [], []
        if depth >= 3:
            return total, ["Too many holidays chained in the lookback weeks; have the payroll provider check this one."], preview
        for hd, name in H.holidays_between(lo, hi):
            self.ensure(comp_id, user_id, hd)
        rows = HolidayEntitlement.query.filter(
            HolidayEntitlement.comp_id == comp_id, HolidayEntitlement.user_id == user_id,
            db.or_(HolidayEntitlement.holiday_date.between(lo, hi), HolidayEntitlement.substitute_date.between(lo, hi))).all()
        for e in rows:
            fr = e.frozen or {}
            for part, when in (("holiday", e.holiday_date), ("substitute", e.substitute_date)):
                if not when or not (lo <= when <= hi):
                    continue
                if fr.get(part):
                    total += Decimal(fr[part].get("holiday_pay") or 0)
                    continue
                if e.external_amount is not None and part == "holiday":
                    total += Decimal(e.external_amount)
                    continue
                facts, ev = _parse_facts(e), self.evidence(e, now)
                dec = H.decide(e.holiday_date, facts, ev)
                if dec.status == "needs_review":
                    if part == "holiday":
                        issues.append(f"{e.holiday_name} {e.holiday_date} falls in these lookback weeks and isn't decided "
                                      "yet; vacation pay on its holiday pay is part of this amount. Decide it first.")
                    continue
                if dec.status == "not_owed" or (part == "holiday" and not dec.holiday_pay) or \
                        (part == "substitute" and not dec.substitute):
                    continue
                wsd = compliance.policy_facts(e.pay_location_id).week_start_day
                lb = self.lookback(comp_id, user_id, when if part == "substitute" else e.holiday_date, wsd,
                                   None, now, depth + 1)
                if lb.get("amount") is None:
                    issues.append(f"{e.holiday_name} {e.holiday_date} in these lookback weeks has no amount yet.")
                    continue
                total += Decimal(lb["amount"])
                preview.append(f"{e.holiday_name} {e.holiday_date} (not yet approved)")
        return total, issues, preview

    # ── Evaluate one entitlement ──────────────────────────────────────────────────────────────
    def evaluate(self, ent: HolidayEntitlement, approving=None, now=None):
        now = now or tzu.utc_now()
        facts = _parse_facts(ent)
        ev = self.evidence(ent, now)
        decision = H.decide(ent.holiday_date, facts, ev)
        wsd = compliance.policy_facts(ent.pay_location_id).week_start_day
        actions, flags = list(decision.missing), []
        out = {"ent_id": ent.ent_id, "user_id": ent.user_id, "name": _name(ent.user_id),
               "comp_id": ent.comp_id, "pay_location_id": ent.pay_location_id,
               "holiday_date": ent.holiday_date.isoformat(), "holiday_name": ent.holiday_name,
               "facts": {k: _d(v) for k, v in facts.items()}, "evidence": ev, "decision": decision.as_dict(),
               "decided_by": ent.decided_by, "decided_at": _d(ent.decided_at),
               "holiday_component": None, "substitute_component": None,
               "external": ({"amount": _money(ent.external_amount), "reference": ent.external_reference,
                             "by": ent.external_by, "at": _d(ent.external_at)} if ent.external_amount is not None else None)}
        if ev["open_entries_on_holiday"]:
            actions.append("A punch on the holiday has no clock-out; correct it so holiday hours are known.")

        emp_end = self._employment_end(ent)
        if decision.status == "ready" and decision.holiday_pay:
            lb = self.lookback(ent.comp_id, ent.user_id, ent.holiday_date, wsd, approving, now)
            out["holiday_component"] = {"kind": "holiday_pay", "pay_date": ent.holiday_date.isoformat(), "lookback": lb,
                                        "holiday_pay": lb["amount"], "status": lb["status"]}
            actions += lb["issues"]
        if decision.status == "ready" and decision.substitute:
            sub = self._substitute(ent, wsd, approving, now, emp_end)
            out["substitute_component"] = sub
            actions += sub["actions"]
            flags += sub["flags"]
        if decision.premium_hours:
            out["premium_note"] = ("Hours worked on the holiday are paid at 1.5x the regular rate on the timesheet "
                                   "of the store where they were worked, and don't count toward overtime (s. 31).")
        if decision.regular_hours:
            out["regular_note"] = ("Hours worked on the holiday are paid at the regular rate and count toward "
                                   "overtime; the substitute day carries the public holiday pay.")
        if ent.external_amount is not None:
            actions = [a for a in actions if "Room and board" not in a]
        out["actions"] = actions
        out["flags"] = flags
        out["status"] = self._status(decision, out, ent)
        # Frozen results and changed inputs since approval
        fr = ent.frozen or {}
        out["frozen"] = fr or None
        for part in ("holiday", "substitute"):
            comp = out.get(f"{part}_component")
            if comp and fr.get(part) and comp.get("lookback") and \
                    fr[part].get("fingerprint") and comp["lookback"].get("fingerprint") != fr[part]["fingerprint"]:
                out["flags"].append(f"The {part} pay inputs changed after approval (a correction in the lookback "
                                    "weeks). Reopen and adjust through the normal process.")
        out["holiday_period_id"], out["substitute_period_id"] = ent.holiday_period_id, ent.substitute_period_id
        out["history"] = ent.history or []
        return out

    @staticmethod
    def _status(decision, out, ent):
        if ent.external_amount is not None:
            return "resolved_external"
        if decision.status == "not_owed":
            return "not_owed"
        if decision.status == "needs_review" or out["actions"]:
            return "needs_review"
        comps = [c for c in (out["holiday_component"], out["substitute_component"]) if c]
        if out["holiday_component"] and out["holiday_component"].get("status") == "future":
            return "upcoming"
        if any(c.get("status") == "preview" for c in comps):
            return "preview"
        return "ready"

    def _employment_end(self, ent):
        emps = Employment.query.filter_by(user_id=ent.user_id, comp_id=ent.comp_id).all()
        if any(e.status == "active" and e.end_date is None for e in emps):
            return None
        ends = [e.end_date for e in emps if e.end_date]
        return max(ends) if ends else None

    def _substitute(self, ent, wsd, approving, now, emp_end):
        hd = ent.holiday_date
        ext_ok = bool(ent.extension_agreement_date and ent.extension_agreement_date < hd)
        deadline = H.substitute_deadline(hd, ext_ok)
        today = now.date()
        sub = {"kind": "substitute", "substitute_date": _d(ent.substitute_date), "deadline": deadline.isoformat(),
               "statement_given_on": _d(ent.statement_given_on),
               "extension_agreement_date": _d(ent.extension_agreement_date), "actions": [], "flags": []}
        if ent.extension_agreement_date and not ext_ok:
            sub["flags"].append("The 12-month extension agreement is dated on or after the holiday, so the 3-month "
                                "limit applies.")
        if emp_end and (ent.substitute_date is None or ent.substitute_date > emp_end):
            # s. 32: employment ended before the substitute day: pay public holiday pay with final pay,
            # calculated on the four work weeks before the actual holiday.
            lb = self.lookback(ent.comp_id, ent.user_id, hd, wsd, approving, now)
            sub.update(status_label="employment ended: pay out", pay_date=emp_end.isoformat(), lookback=lb,
                       holiday_pay=lb["amount"], status=lb["status"], termination=True)
            sub["actions"] += lb["issues"]
            sub["flags"].append(f"Employment ended {emp_end} before the substitute day: pay this with final pay, by "
                                "the later of 7 days after the end or the next regular pay day (ss. 32, 11(5)).")
            return sub
        if ent.substitute_date is None:
            sub.update(status_label="to schedule", pay_date=None, holiday_pay=None, status="outstanding")
            msg = f"Schedule the substitute day (on an ordinary working day, by {deadline})"
            if today < hd:
                msg += " and give the written statement before the holiday"
            sub["actions" if today > deadline else "flags"].append(msg + ".")
            return sub
        if ent.substitute_date > deadline:
            sub["actions"].append(f"The substitute day {ent.substitute_date} is after the limit {deadline}. Move it, "
                                  "or record a 12-month agreement made before the holiday.")
        if ent.statement_given_on is None:
            sub["flags"].append("No date recorded for when the written statement was given. Print it, give it, then "
                                "record the date (printing doesn't prove delivery).")
        elif ent.statement_given_on >= hd:
            sub["flags"].append(f"The written statement was given {ent.statement_given_on}, not before the holiday "
                                "(ss. 27(2.1), 28(2.1), 29(1.1), 30(2.1)). The pay is still owed.")
        lb = self.lookback(ent.comp_id, ent.user_id, ent.substitute_date, wsd, approving, now)
        sub.update(status_label="scheduled" if ent.substitute_date >= today else "taken",
                   pay_date=ent.substitute_date.isoformat(), lookback=lb, holiday_pay=lb["amount"],
                   status="outstanding" if lb["status"] == "future" else lb["status"])
        sub["actions"] += lb["issues"]
        return sub

    # ── Pay period integration ────────────────────────────────────────────────────────────────
    def period_items(self, p: PayPeriod, user_id, approving=False, now=None):
        """Holiday items for this employee on this store's pay period: components payable in it
        (holiday pay, substitute-day pay, termination payout), plus holidays worked at this store
        (their hours' treatment depends on the decision)."""
        if not self.is_ontario(p.location_id):
            return []
        appr = (p.location_id, p.start_date, p.end_date, user_id) if approving else None
        items = []
        seen = set()
        rows = HolidayEntitlement.query.filter(HolidayEntitlement.user_id == user_id).all()
        for ent in rows:
            loc_comp = Location.query.get(p.location_id).comp_id
            if ent.comp_id != loc_comp:
                continue
            in_period = p.start_date <= ent.holiday_date <= p.end_date
            sub_in = ent.substitute_date and p.start_date <= ent.substitute_date <= p.end_date
            worked_here = in_period and any(loc == p.location_id for _, loc, _ in
                                            self._company_entries(ent.comp_id, user_id, ent.holiday_date, ent.holiday_date))
            pays_here = ent.pay_location_id == p.location_id
            if not (worked_here or (pays_here and (in_period or sub_in or self._employment_end(ent)))):
                continue
            ev = self.evaluate(ent, appr, now)
            parts = []
            hc, sc = ev["holiday_component"], ev["substitute_component"]
            if pays_here and hc and in_period:
                parts.append(("holiday", hc))
            if pays_here and sc and sc.get("pay_date") and p.start_date <= date.fromisoformat(sc["pay_date"]) <= p.end_date:
                parts.append(("substitute", sc))
            if not (parts or worked_here or (pays_here and in_period)):
                continue
            payable = []
            for part, comp in parts:
                already = ent.holiday_period_id if part == "holiday" else ent.substitute_period_id
                amount = comp.get("holiday_pay")
                if ent.external_amount is not None:
                    amount = _money(ent.external_amount)
                payable.append({"part": part, "pay_date": comp.get("pay_date"), "holiday_pay": amount,
                                "status": comp.get("status"), "window_start": (comp.get("lookback") or {}).get("window_start"),
                                "window_end": (comp.get("lookback") or {}).get("window_end"),
                                "formula": (comp.get("lookback") or {}).get("formula"),
                                "fingerprint": (comp.get("lookback") or {}).get("fingerprint"),
                                "already_paid_in_period": already if already and already != p.period_id else None})
            key = ent.ent_id
            if key in seen:
                continue
            seen.add(key)
            items.append({**ev, "payable": payable, "pays_here": pays_here, "worked_here": worked_here})
        return items

    def blocking(self, items):
        """Messages that stop approval: unresolved decisions or amounts in this period."""
        out = []
        for it in items:
            if it["status"] in ("ready", "not_owed", "resolved_external"):
                # an outstanding future substitute doesn't block
                continue
            label = f"{it['name']} — {it['holiday_name']} {it['holiday_date']}"
            if it["status"] == "preview":
                out.append(f"{label}: holiday pay uses earnings not yet approved at another store. Approve those first.")
            else:
                first = (it["actions"] or ["needs review"])[0]
                out.append(f"{label}: {first}")
        return out

    def freeze(self, p, user_id, items, approval_at):
        """On approval: freeze each payable part to this period, once. Locks the rows so two
        concurrent approvals (two stores, retries) can't pay the same part twice."""
        for it in items:
            ent = HolidayEntitlement.query.filter_by(ent_id=it["ent_id"]).with_for_update().first()
            fr = dict(ent.frozen or {})
            for pay in it["payable"]:
                col = "holiday_period_id" if pay["part"] == "holiday" else "substitute_period_id"
                current = getattr(ent, col)
                if current and current != p.period_id:
                    continue
                setattr(ent, col, p.period_id)
                fr[pay["part"]] = {"period_id": p.period_id, "holiday_pay": pay["holiday_pay"],
                                   "fingerprint": pay.get("fingerprint"), "decision": it["decision"],
                                   "facts": it["facts"], "evidence": it["evidence"], "window_start": pay.get("window_start"),
                                   "window_end": pay.get("window_end"), "formula": pay.get("formula"),
                                   "rule_version": "ON-PartX 2026-12-23", "frozen_at": approval_at.isoformat()}
            ent.frozen = fr
            ent.history = (ent.history or []) + [{"action": "frozen", "period_id": p.period_id,
                                                  "at": approval_at.isoformat()}]

    def unfreeze(self, p, user_id):
        for ent in HolidayEntitlement.query.filter_by(user_id=user_id).with_for_update().all():
            fr = dict(ent.frozen or {})
            changed = False
            for part, col in (("holiday", "holiday_period_id"), ("substitute", "substitute_period_id")):
                if getattr(ent, col) == p.period_id:
                    setattr(ent, col, None)
                    fr.pop(part, None)
                    changed = True
            if changed:
                ent.frozen = fr or None
                ent.history = (ent.history or []) + [{"action": "unfrozen", "period_id": p.period_id,
                                                      "at": datetime.utcnow().isoformat()}]

    def premium_entry_ids(self, user_id, comp_id, facts_list):
        """Entries worked on an Ontario public holiday whose decision pays them at premium."""
        cand = {}
        for f in facts_list:
            loc = f.location_id
            if loc is None:
                continue
            d = f.start.astimezone(store_tz(loc)).date()
            if H.holiday_name(d) and self.is_ontario(loc):
                cand.setdefault(d, []).append(f.entry_id)
        if not cand:
            return set()
        out = set()
        for d, ids in cand.items():
            ent = HolidayEntitlement.query.filter_by(comp_id=comp_id, user_id=user_id, holiday_date=d).first()
            if not ent:
                continue
            ev = {"worked_minutes_on_holiday": sum(
                sum((e - s).total_seconds() / 60 for s, e, _ in work_spans(f)) for f in facts_list if f.entry_id in ids),
                "last_first": None}
            sched = self._company_shifts(comp_id, user_id, d, d)
            ev["scheduled_minutes_on_holiday"] = sum(
                max((tzu.as_aware_utc(s.end_time) - tzu.as_aware_utc(s.start_time)).total_seconds() / 60
                    - (s.break_minutes or 0), 0) for s, _ in sched)
            facts = _parse_facts(ent)
            dec = H.decide(d, {**facts, "qualification": facts.get("qualification") or "met"}, ev)
            if dec.premium_hours:
                out |= set(ids)
        return out

    # ── Reviewer actions (permissions on every call) ──────────────────────────────────────────
    def _get(self, ent_id):
        ent = HolidayEntitlement.query.get(ent_id)
        if not ent:
            raise LookupError("Holiday entitlement not found")
        return ent

    def list(self, *, caller_user_id, location_id, start=None, end=None):
        assert_can_view(caller_user_id, location_id)
        tz = store_tz(location_id)
        today = tzu.local_today(tz)
        start = tzu.parse_date(start) if start else today - timedelta(days=45)
        end = tzu.parse_date(end) if end else today + timedelta(days=45)
        if not start or not end:
            raise ValueError("start and end must be YYYY-MM-DD")
        out = []
        for hd, name in H.holidays_between(start, end):
            comp_id, users = self.covered(location_id, hd)
            rows = [self.ensure(comp_id, u, hd) for u in users]
            items = [self.evaluate(e) for e in rows if e and (e.pay_location_id == location_id)]
            out.append({"holiday_date": hd.isoformat(), "holiday_name": name, "employees": items,
                        "summary": {k: sum(1 for i in items if i["status"] == k)
                                    for k in ("ready", "needs_review", "preview", "not_owed", "resolved_external")}})
        subs = []
        for e in HolidayEntitlement.query.filter(HolidayEntitlement.pay_location_id == location_id).all():
            if e.substitute_date is None and e.holiday_date < start:
                ev = self.evaluate(e)
                if ev["decision"]["substitute"] and ev["status"] != "resolved_external":
                    subs.append(ev)
        return {"location_id": location_id, "start": start.isoformat(), "end": end.isoformat(),
                "holidays": out, "outstanding_substitutes": subs,
                "can_decide": _role(_employment_at(caller_user_id, location_id)) in APPROVER_ROLES,
                "can_record_earnings": _role(_employment_at(caller_user_id, location_id)) in OWNER_ROLES}

    def get(self, *, caller_user_id, ent_id):
        ent = self._get(ent_id)
        assert_can_view(caller_user_id, ent.pay_location_id)
        return self.evaluate(ent)

    def record_decision(self, *, caller_user_id, ent_id, data):
        ent = self._get(ent_id)
        assert_can_change(caller_user_id, ent.pay_location_id)
        self._assert_not_frozen(ent, "holiday")
        new = dict(ent.facts or {})
        for k in FACT_KEYS:
            if k not in data:
                continue
            v = data[k]
            if k in CHOICES and v not in CHOICES[k]:
                raise ValueError(f"{k} must be one of {', '.join(str(c) for c in CHOICES[k] if c)}")
            if k in DATE_FACTS and v:
                if not tzu.parse_date(v):
                    raise ValueError(f"{k} must be YYYY-MM-DD")
            if k in ("ordinary_working_day", "on_vacation", "leave_or_layoff", "part_x_exempt", "room_and_board") \
                    and v is not None:
                v = bool(v)
            if isinstance(v, str):
                v = v.strip()[:2000]
            new[k] = v
        for k in DATE_FACTS:
            ref = k.replace("_date", "_ref")
            if new.get(k) and not (new.get(ref) or "").strip():
                raise ValueError(f"Give a reference for the agreement ({ref}): where the signed or electronic copy is kept.")
        if new.get("qualification") in ("failed", "reasonable_cause") or new.get("holiday_work") in (
                "reasonable_cause", "no_reasonable_cause"):
            if not (new.get("note") or "").strip():
                raise ValueError("Explain the attendance decision in the note (what happened and the evidence).")
        before = ent.facts or {}
        ent.facts = new
        ent.decided_by, ent.decided_at = caller_user_id, datetime.utcnow()
        ent.history = (ent.history or []) + [{"action": "decision", "by": caller_user_id, "at": ent.decided_at.isoformat(),
                                              "before": before, "after": new}]
        db.session.commit()
        return self.evaluate(ent)

    def set_substitute(self, *, caller_user_id, ent_id, data):
        ent = self._get(ent_id)
        assert_can_change(caller_user_id, ent.pay_location_id)
        self._assert_not_frozen(ent, "substitute")
        before = {"substitute_date": _d(ent.substitute_date), "statement_given_on": _d(ent.statement_given_on),
                  "extension_agreement_date": _d(ent.extension_agreement_date)}
        for k in ("substitute_date", "statement_given_on", "extension_agreement_date"):
            if k in data:
                v = tzu.parse_date(data[k]) if data[k] else None
                if data[k] and not v:
                    raise ValueError(f"{k} must be YYYY-MM-DD")
                setattr(ent, k, v)
        if ent.substitute_date == ent.holiday_date:
            raise ValueError("The substitute day can't be the holiday itself.")
        if ent.statement_given_on and ent.statement_given_on > tzu.local_today(store_tz(ent.pay_location_id)):
            raise ValueError("The statement can't be recorded as given in the future. Record it once it's given.")
        if ent.extension_agreement_date and not (data.get("extension_agreement_ref") or "").strip() \
                and "extension_agreement_date" in data:
            raise ValueError("Give a reference for the 12-month extension agreement.")
        after = {"substitute_date": _d(ent.substitute_date), "statement_given_on": _d(ent.statement_given_on),
                 "extension_agreement_date": _d(ent.extension_agreement_date),
                 "extension_agreement_ref": data.get("extension_agreement_ref")}
        ent.history = (ent.history or []) + [{"action": "substitute", "by": caller_user_id,
                                              "at": datetime.utcnow().isoformat(), "before": before, "after": after}]
        db.session.commit()
        return self.evaluate(ent)

    def resolve_external(self, *, caller_user_id, ent_id, data):
        """A payroll provider's calculation replaces ProShifts' (audited)."""
        ent = self._get(ent_id)
        assert_can_change(caller_user_id, ent.pay_location_id)
        self._assert_not_frozen(ent, "holiday")
        if data.get("amount") in (None, ""):
            before = _money(ent.external_amount)
            ent.external_amount = ent.external_reference = ent.external_by = ent.external_at = None
            ent.history = (ent.history or []) + [{"action": "external_cleared", "by": caller_user_id,
                                                  "at": datetime.utcnow().isoformat(), "before": before}]
            db.session.commit()
            return self.evaluate(ent)
        try:
            amt = H.money(Decimal(str(data["amount"])))
        except Exception:
            raise ValueError("amount must be a number")
        if amt < 0:
            raise ValueError("amount can't be negative")
        ref = (data.get("reference") or "").strip()
        if not ref:
            raise ValueError("Give the payroll provider's reference for this calculation.")
        ent.external_amount, ent.external_reference = amt, ref[:500]
        ent.external_by, ent.external_at = caller_user_id, datetime.utcnow()
        ent.history = (ent.history or []) + [{"action": "external", "by": caller_user_id, "at": ent.external_at.isoformat(),
                                              "amount": str(amt), "reference": ref[:500]}]
        db.session.commit()
        return self.evaluate(ent)

    @staticmethod
    def _assert_not_frozen(ent, part):
        pid = ent.holiday_period_id if part == "holiday" else ent.substitute_period_id
        if pid:
            p = PayPeriod.query.get(pid)
            if p and p.status == "closed":
                raise ValueError("This holiday is in a closed pay period. An owner must reopen it first.")
            raise ValueError("This holiday is in an approved timesheet. Unapprove that timesheet to change it.")

    def statement_html(self, *, caller_user_id, ent_id):
        ent = self._get(ent_id)
        assert_can_view(caller_user_id, ent.pay_location_id)
        if not ent.substitute_date:
            raise ValueError("Set the substitute day first.")
        loc = Location.query.get(ent.pay_location_id)
        esc = lambda s: (str(s or "")).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
        return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Substitute holiday statement</title>
<style>body{{font:12pt Georgia,serif;max-width:40em;margin:3em auto;line-height:1.5}}td{{padding:.3em 1em .3em 0}}
.line{{border-bottom:1px solid #000;display:inline-block;min-width:12em}}@media print{{button{{display:none}}}}</style></head>
<body><h2>Written statement: substitute day for a public holiday</h2>
<p>Under the <i>Employment Standards Act, 2000</i> (Ontario), this statement gives the day substituted for a public holiday.</p>
<table><tr><td>Employer / store</td><td>{esc(loc.loc_name)}</td></tr>
<tr><td>Employee</td><td>{esc(_name(ent.user_id))}</td></tr>
<tr><td>Public holiday</td><td>{esc(ent.holiday_name)}, {ent.holiday_date:%A %B %d, %Y}</td></tr>
<tr><td>Substitute day off with public holiday pay</td><td><b>{ent.substitute_date:%A %B %d, %Y}</b></td></tr>
<tr><td>Date this statement was given to the employee</td><td><span class="line">&nbsp;</span></td></tr></table>
<p>The statement must be given before the public holiday. Printing it does not record delivery: once given, record the
date in ProShifts.</p><button onclick="print()">Print</button></body></html>"""

    # ── Verified earnings records (owners and GMs only) ───────────────────────────────────────
    def _owner_for(self, caller_user_id, comp_id, user_id):
        loc = self.pay_location(user_id, comp_id)
        if loc is None:
            raise LookupError("Employee not found at this company")
        emp = _employment_at(caller_user_id, loc)
        if _role(emp) not in OWNER_ROLES:
            raise PermissionError("Only an owner or general manager can record verified earnings")
        return loc

    def list_earnings(self, *, caller_user_id, location_id, user_id):
        assert_can_view(caller_user_id, location_id)
        comp_id = Location.query.get(location_id).comp_id
        if self.pay_location(user_id, comp_id) is None:
            raise LookupError("Employee not found at this company")
        rows = (HolidayEarningsRecord.query.filter_by(comp_id=comp_id, user_id=user_id)
                .order_by(HolidayEarningsRecord.start_date).all())
        return {"records": [self._rec(r) for r in rows]}

    def add_earnings(self, *, caller_user_id, location_id, data):
        comp_id = Location.query.get(location_id).comp_id
        try:
            user_id = int(data.get("user_id"))
        except (TypeError, ValueError):
            raise ValueError("user_id is required")
        self._owner_for(caller_user_id, comp_id, user_id)
        kind = data.get("kind") or "earnings"
        if kind not in ("earnings", "vacation_pay"):
            raise ValueError("kind must be earnings or vacation_pay")
        start, end = tzu.parse_date(data.get("start_date") or ""), tzu.parse_date(data.get("end_date") or "")
        if not start or not end or end < start:
            raise ValueError("start_date and end_date must be YYYY-MM-DD, end on or after start")
        ref = (data.get("external_reference") or "").strip()
        if not ref:
            raise ValueError("external_reference is required (the payroll record this comes from)")

        def amt(key, required):
            v = data.get(key)
            if v in (None, ""):
                if required:
                    raise ValueError(f"{key} is required (enter 0 for a verified zero)")
                return None
            try:
                x = H.money(Decimal(str(v)))
            except Exception:
                raise ValueError(f"{key} must be a number")
            if x < 0:
                raise ValueError(f"{key} can't be negative")
            return x
        regular = amt("regular_wages", kind == "earnings")
        vacation = amt("vacation_pay", True)
        if kind == "earnings":
            hs = self._history_start(comp_id, user_id)
            if hs and end >= hs:
                raise ValueError(f"ProShifts holds this store's records from {hs}. Verified earnings records are for "
                                 "earlier dates only, so nothing is counted twice.")
        # No overlapping records of the same kind (serialised per employee with an advisory lock).
        db.session.execute(db.text("SELECT pg_advisory_xact_lock(:k)"), {"k": 7_000_000 + user_id})
        clash = HolidayEarningsRecord.query.filter(
            HolidayEarningsRecord.comp_id == comp_id, HolidayEarningsRecord.user_id == user_id,
            HolidayEarningsRecord.kind == kind, HolidayEarningsRecord.voided_at.is_(None),
            HolidayEarningsRecord.start_date <= end, HolidayEarningsRecord.end_date >= start).first()
        if clash:
            raise ValueError(f"These dates overlap record {clash.external_reference} ({clash.start_date}–{clash.end_date}). "
                             "Void that one first if it's wrong.")
        r = HolidayEarningsRecord(comp_id=comp_id, user_id=user_id, kind=kind, start_date=start, end_date=end,
                                  regular_wages=regular, vacation_pay=vacation, external_reference=ref[:500],
                                  note=(data.get("note") or "")[:2000] or None, recorded_by=caller_user_id,
                                  recorded_at=datetime.utcnow())
        db.session.add(r)
        db.session.commit()
        return self._rec(r)

    def void_earnings(self, *, caller_user_id, record_id, reason):
        r = HolidayEarningsRecord.query.get(record_id)
        if not r:
            raise LookupError("Record not found")
        self._owner_for(caller_user_id, r.comp_id, r.user_id)
        if r.voided_at:
            raise ValueError("Already voided")
        if not (reason or "").strip():
            raise ValueError("Give a reason for voiding this record")
        r.voided_at, r.voided_by, r.void_reason = datetime.utcnow(), caller_user_id, reason.strip()[:2000]
        db.session.commit()
        return self._rec(r)

    @staticmethod
    def _rec(r):
        return {"record_id": r.record_id, "user_id": r.user_id, "kind": r.kind, "start_date": r.start_date.isoformat(),
                "end_date": r.end_date.isoformat(), "regular_wages": _money(r.regular_wages),
                "vacation_pay": _money(r.vacation_pay), "external_reference": r.external_reference, "note": r.note,
                "recorded_by": r.recorded_by, "recorded_at": _d(r.recorded_at), "voided_at": _d(r.voided_at),
                "void_reason": r.void_reason}


def _name(user_id):
    u = AppUser.query.get(user_id)
    return (u.display_name or u.username) if u else None


def entry_pay(t: TimeEntry, rate: Decimal, overtime_minutes: float, premium: bool, facts=None):
    """Money for one finished entry (Decimal): regular wages (ESA s. 1 sense: excludes overtime
    pay, premium pay and public holiday pay), overtime pay at 1.5x, premium pay at 1.5x. Premium
    hours include their base wage exactly once. Paid eating periods and rounding are paid at the
    regular rate."""
    from rules.engine import work_spans as _ws
    if facts is None:
        loc = entry_store(t)
        fl = {f.entry_id: f for f in compliance.work_facts(
            t.user_id, Location.query.get(loc).comp_id, tzu.as_aware_utc(t.clock_in) - timedelta(minutes=1),
            tzu.as_aware_utc(t.clock_out) + timedelta(minutes=1), mark_premium=False)}
        facts = fl.get(t.entry_id)
    worked = Decimal(str(sum((e - s).total_seconds() / 60 for s, e, _ in _ws(facts)))) if facts else ZERO
    paid_eating = Decimal(str(sum(b.minutes for b in facts.breaks if b.kind == "eating" and b.paid))) if facts else ZERO
    delta = ZERO
    if t.payable_clock_in is not None or t.payable_clock_out is not None:
        pin = tzu.as_aware_utc(t.payable_clock_in or t.clock_in)
        pout = tzu.as_aware_utc(t.payable_clock_out or t.clock_out)
        delta = Decimal(str(((pout - pin) - (tzu.as_aware_utc(t.clock_out) - tzu.as_aware_utc(t.clock_in))).total_seconds() / 60))
    rate = Decimal(rate)
    ot = min(Decimal(str(overtime_minutes or 0)), worked)
    prem_min = worked if premium else ZERO
    if premium:
        ot = ZERO
    reg_min = worked - ot - prem_min + paid_eating + delta
    sixty = Decimal(60)
    return {"regular_minutes": reg_min, "overtime_minutes": ot, "premium_minutes": prem_min,
            "regular_wages": H.money(reg_min / sixty * rate),
            "overtime_pay": H.money(ot / sixty * rate * Decimal("1.5")),
            "premium_pay": H.premium_pay(prem_min, rate)}
