"""Ontario public holiday pay (ESA Part X, M7 + M7.1 corrections): one server-side calculation.

Three separately testable layers:
  facts      what a reviewer established (stored on HolidayEntitlement.facts) plus the evidence
             computed here (hours on the holiday, the last-and-first check);
  decision   rules.holidays.decide(): which path applies and what is owed (pure); plan() gives the
             same arrangement before attendance is known, to prepare substitute-day terms;
  money      lookback(): regular wages + vacation pay in the four work weeks before, / 20.

The same evaluation feeds the manager review (/compliance/holidays), the pay-period timesheet,
the approval snapshot and the payroll CSV. Never fabricates a zero or a final amount: missing
history, unknown vacation-pay method or unclear facts make the item `needs_review`.

M7.1 (independent review, Dec 28, 2026): provider amounts are paid (R1); s. 29(4) and the
guide's approved-time-off rule (R2); substitute terms before attendance is known (R3); the view
and the approval agree on biweekly periods (R4); one vacation-pay source per day (R5); approved
history never repriced (R6); approved decisions locked, row-level conflicts detected (R7);
GMs covered, an effective-dated primary payroll store, scoped earnings and staff views (R8).
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy.dialects.postgresql import insert as pg_insert

from extensions import db
from models import (AppUser, Employment, HolidayEarningsRecord, HolidayEntitlement, HolidaySettlement, LaborPolicy,
                    Location, PayPeriod, PayrollExport, PayrollStoreAssignment, Shift, ShiftAssignment, TimeEntry,
                    TimeOffRequest, TimesheetApproval)
from rules import holidays as H
from rules.engine import work_spans
from services.compliance_service import ComplianceService, _employment_at, _role, assert_can_change, assert_can_view
from utils import timezones as tzu
from utils.roles import APPROVER_ROLES, OWNER_ROLES

compliance = ComplianceService()
ZERO = Decimal("0")
FACT_KEYS = ("is_employee", "ordinary_working_day", "on_vacation", "leave_or_layoff", "part_x_exempt", "exemption_basis",
             "room_and_board", "work_arrangement", "work_agreement_date", "work_agreement_ref", "compensation",
             "premium_agreement_date", "premium_agreement_ref", "pay_instead_agreement_date",
             "pay_instead_agreement_ref", "qualification", "holiday_work", "note")
BOOL_FACTS = ("is_employee", "ordinary_working_day", "on_vacation", "leave_or_layoff", "part_x_exempt", "room_and_board")
DATE_FACTS = ("work_agreement_date", "premium_agreement_date", "pay_instead_agreement_date")
CHOICES = {"work_arrangement": ("none", "required", "agreed", None), "compensation": ("premium", "substitute", None),
           "qualification": ("met", "reasonable_cause", "failed", None),
           "holiday_work": ("completed", "reasonable_cause", "no_reasonable_cause", None)}
VACATION_METHODS = ("each_pay", "when_taken")
HOURS_TREATMENTS = ("premium", "regular")
RULE_VERSION = "ON-PartX 2026-12-28 (M7.1)"
# App roles grant permissions; they don't say whether someone is an employee (R12). A person whose
# app role at a store is "owner" may or may not be employed there, so they are asked about.
EMPLOYMENT_UNKNOWN_ROLES = ("owner",)


class ConflictError(ValueError):
    """Two requests changed the same holiday at once: nothing was saved; reload and try again."""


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


def _basis(ent):
    """Everything a decision rests on, for detecting a change between evaluation and approval."""
    return _fingerprint({"facts": ent.facts or {}, "ext": [_money(ent.external_amount), ent.external_reference,
                                                           _d(ent.external_pay_date), ent.external_hours_treatment],
                         "pay_loc": ent.pay_location_id})


def _span(a: date, b: date):
    return {a + timedelta(days=i) for i in range((b - a).days + 1)}


def store_tz(loc_id):
    return tzu.location_tz_by_id(loc_id)


def entry_store(t: TimeEntry):
    if t.shift and t.shift.location_id:
        return t.shift.location_id
    return shiftless_store(t)[0]


def shiftless_store(t: TimeEntry):
    """(store, confirmed) for a punch with no shift (N2). One store: that store. Several stores of
    one employer: the primary payroll store confirmed for that date. Otherwise the earliest
    active job, unconfirmed: the punch then blocks approval wherever it is listed."""
    emps = Employment.query.filter(Employment.user_id == t.user_id, Employment.location_id.isnot(None)).all()
    ordered = sorted(emps, key=lambda e: (e.status != "active", e.emp_id))
    first = ordered[0].location_id if ordered else None
    if len({e.location_id for e in emps}) <= 1:
        return first, True
    comps = {e.comp_id for e in emps}
    if len(comps) == 1:
        day = tzu.as_aware_utc(t.clock_in).astimezone(store_tz(first)).date()
        loc, ok, _ = HolidayService().resolve_pay_store(next(iter(comps)), t.user_id, day)
        if ok:
            return loc, True
    return first, False


def local_day(t: TimeEntry, loc_id=None):
    """The day an entry belongs to: its start day in the store's time (Ministry policy, Part I:
    an overnight shift belongs to the calendar day on which it began). Kept by owner decision."""
    loc_id = loc_id or entry_store(t)
    return tzu.as_aware_utc(t.clock_in).astimezone(store_tz(loc_id)).date()


def _covers(e: Employment, day: date):
    return (e.start_date or date.min) <= day and (e.end_date is None or e.end_date >= day)


class HolidayService:
    # ── Who, where ────────────────────────────────────────────────────────────────────────────
    @staticmethod
    def is_ontario(loc_id):
        row = LaborPolicy.query.get(loc_id)
        return (row.jurisdiction if row else "CA-ON") == "CA-ON"

    @staticmethod
    def stores_at_employer(comp_id, user_id, day=None):
        emps = Employment.query.filter(Employment.user_id == user_id, Employment.comp_id == comp_id,
                                       Employment.location_id.isnot(None)).all()
        if day is not None:
            on_day = {e.location_id for e in emps if _covers(e, day)}
            if on_day:
                return on_day
        return {e.location_id for e in emps}

    def resolve_pay_store(self, comp_id, user_id, day: date):
        """(store, confirmed, how). The primary payroll store recorded for that date wins; an
        employee with one store at this employer is paid there; otherwise the store is provisional
        (earliest active job) and the item asks for a confirmed assignment."""
        a = (PayrollStoreAssignment.query
             .filter(PayrollStoreAssignment.comp_id == comp_id, PayrollStoreAssignment.user_id == user_id,
                     PayrollStoreAssignment.effective_from <= day,
                     db.or_(PayrollStoreAssignment.effective_to.is_(None), PayrollStoreAssignment.effective_to >= day))
             .order_by(PayrollStoreAssignment.effective_from.desc()).first())
        if a:
            return a.location_id, True, "primary payroll store"
        stores = self.stores_at_employer(comp_id, user_id, day)
        if len(stores) == 1:
            return next(iter(stores)), True, "only store"
        emp = (Employment.query.filter(Employment.user_id == user_id, Employment.comp_id == comp_id,
                                       Employment.location_id.isnot(None))
               .order_by(Employment.status != "active", Employment.emp_id).first())
        return (emp.location_id if emp else None), False, "provisional"

    def pay_location(self, user_id, comp_id, day=None):
        return self.resolve_pay_store(comp_id, user_id, day or date.today())[0]

    def ensure(self, comp_id, user_id, holiday: date):
        """The entitlement row, created once. The insert runs in its own short transaction
        (INSERT ... ON CONFLICT DO NOTHING), so it never commits or releases the caller's
        transaction and its locks, and concurrent creators converge on one row (R7)."""
        ent = HolidayEntitlement.query.filter_by(comp_id=comp_id, user_id=user_id, holiday_date=holiday).first()
        if ent:
            return ent
        loc = self.resolve_pay_store(comp_id, user_id, holiday)[0]
        if loc is None:
            return None
        stmt = pg_insert(HolidayEntitlement.__table__).values(
            comp_id=comp_id, user_id=user_id, pay_location_id=loc, holiday_date=holiday,
            holiday_name=H.holiday_name(holiday) or "Public holiday", facts={}, history=[],
            created_at=datetime.utcnow()).on_conflict_do_nothing(constraint="uq_holiday_entitlement")
        with db.engine.begin() as conn:
            conn.execute(stmt)
        return HolidayEntitlement.query.filter_by(comp_id=comp_id, user_id=user_id, holiday_date=holiday).first()

    def covered(self, location_id, holiday: date):
        """Everyone with an employment record at this store on the holiday, whatever their app role
        (part-time, new, no shift, General Managers and owners included), plus anyone who worked the
        holiday here. Whether an owner is an employee is an employment fact, asked in the review (R12)."""
        loc = Location.query.get(location_id)
        users = {e.user_id for e in Employment.query.filter(Employment.location_id == location_id).all()
                 if _covers(e, holiday) and (e.status == "active" or (e.end_date and e.end_date >= holiday))}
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
    def _approved_off(comp_id, user_id, lo_day, hi_day):
        """Days the employer agreed the employee wouldn't work (approved time off)."""
        out = set()
        for r in TimeOffRequest.query.filter(TimeOffRequest.user_id == user_id, TimeOffRequest.comp_id == comp_id,
                                             TimeOffRequest.status == "approved", TimeOffRequest.start_date <= hi_day,
                                             TimeOffRequest.end_date >= lo_day).all():
            out |= _span(max(r.start_date, lo_day), min(r.end_date, hi_day))
        return out

    @staticmethod
    def _shift_minutes(s):
        return max((tzu.as_aware_utc(s.end_time) - tzu.as_aware_utc(s.start_time)).total_seconds() / 60
                   - (s.break_minutes or 0), 0)

    @staticmethod
    def _work_minutes(t: TimeEntry):
        facts = {f.entry_id: f for f in compliance.work_facts(
            t.user_id, Location.query.get(entry_store(t)).comp_id,
            tzu.as_aware_utc(t.clock_in) - timedelta(minutes=1),
            tzu.as_aware_utc(t.clock_out or t.clock_in) + timedelta(minutes=1), mark_premium=False)}
        f = facts.get(t.entry_id)
        return sum((e - s).total_seconds() / 60 for s, e, _ in work_spans(f)) if f else 0.0

    def _day_check(self, comp_id, user_id, day, shifts, now, multi_store):
        """Did the employee work ALL of their regularly scheduled day (guide: "all of")?
        met | pending | unclear | unassigned. A shortfall of any size goes to the reviewer: it is
        never treated as met, and never as a failure either."""
        if any(tzu.as_aware_utc(s.end_time) > now for s in shifts):
            return "pending", "not happened yet"
        entries = self._company_entries(comp_id, user_id, day, day)
        if any(t.clock_out is None for t, _, _ in entries):
            return "unclear", "a punch has no clock-out"
        if not entries:
            return "unclear", "no punches recorded"
        if any(t.shift_id is None and not shiftless_store(t)[1] for t, _, _ in entries):
            return "unassigned", "a punch has no shift, so its store isn't known"
        need = sum(self._shift_minutes(s) for s in shifts)
        got = sum(self._work_minutes(t) for t, _, _ in entries)
        if got >= need:
            return "met", f"worked {got / 60:.2f} of {need / 60:.2f} scheduled hours"
        return "unclear", (f"worked {got / 60:.2f} of {need / 60:.2f} scheduled hours "
                           f"({need - got:.0f} min short): record reasonable cause or a failure")

    def evidence(self, ent: HolidayEntitlement, now=None):
        now = now or tzu.utc_now()
        hd = ent.holiday_date
        multi = len(self.stores_at_employer(ent.comp_id, ent.user_id, hd)) > 1
        on_day = self._company_entries(ent.comp_id, ent.user_id, hd, hd)
        worked = sum(self._work_minutes(t) for t, _, _ in on_day if t.clock_out is not None)
        open_on_day = [t.entry_id for t, _, _ in on_day if t.clock_out is None]
        unassigned_on_day = [t.entry_id for t, _, _ in on_day if t.shift_id is None and not shiftless_store(t)[1]]
        shifts_on_day = self._company_shifts(ent.comp_id, ent.user_id, hd, hd)
        scheduled = sum(self._shift_minutes(s) for s, _ in shifts_on_day)
        span = 60
        around = self._company_shifts(ent.comp_id, ent.user_id, hd - timedelta(days=span), hd + timedelta(days=span))
        off = self._approved_off(ent.comp_id, ent.user_id, hd - timedelta(days=span), hd + timedelta(days=span))
        # Guide (Lev, George): a scheduled day the employer agreed to give off is no longer a
        # regularly scheduled day; the rule moves to the scheduled day before (or after) it.
        before = sorted({d for _, d in around if d < hd and d not in off})
        after = sorted({d for _, d in around if d > hd and d not in off})
        skipped = sorted({d for _, d in around if d in off})
        last_first, detail = "none", {}
        if before and after:
            lb, fa = before[-1], after[0]
            r1 = self._day_check(ent.comp_id, ent.user_id, lb, [s for s, d in around if d == lb], now, multi)
            r2 = self._day_check(ent.comp_id, ent.user_id, fa, [s for s, d in around if d == fa], now, multi)
            detail = {"last_before": lb.isoformat(), "last_before_result": r1[0], "last_before_note": r1[1],
                      "first_after": fa.isoformat(), "first_after_result": r2[0], "first_after_note": r2[1],
                      "approved_days_off_skipped": [d.isoformat() for d in skipped if lb <= d <= fa]}
            states = {r1[0], r2[0]}
            last_first = ("met" if states == {"met"} else "unassigned" if "unassigned" in states
                          else "unclear" if "unclear" in states else "pending")
        elif before or after:
            last_first = "unclear"
            detail = {"last_before": before[-1].isoformat() if before else None,
                      "first_after": after[0].isoformat() if after else None}
        same_weekday = 0
        for k in range(1, 5):
            d = hd - timedelta(weeks=k)
            if self._company_entries(ent.comp_id, ent.user_id, d, d) or self._company_shifts(ent.comp_id, ent.user_id, d, d):
                same_weekday += 1
        holiday_shift_ended = bool(shifts_on_day) and all(tzu.as_aware_utc(s.end_time) <= now for s, _ in shifts_on_day)
        return {"worked_minutes_on_holiday": round(worked, 2), "scheduled_minutes_on_holiday": round(scheduled, 2),
                "open_entries_on_holiday": open_on_day, "unassigned_entries_on_holiday": unassigned_on_day,
                "holiday_shift_ended": holiday_shift_ended, "holiday_started": now.date() >= hd,
                "last_first": last_first, "last_first_detail": detail,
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

    @staticmethod
    def _in_ctx(ctx, loc, d, user_id):
        return bool(ctx and ctx[0] == loc and ctx[3] == user_id and ctx[1] <= d <= ctx[2])

    def lookback(self, comp_id, user_id, anchor: date, week_start_day: int, approving=None, now=None, _depth=0):
        """Regular wages earned + vacation pay payable in the four work weeks before the work week
        containing `anchor`. Returns the amount only when every day is accounted for.

        approving: (location_id, start, end, user_id) of the timesheet these numbers are for. Its
        own days count as final both when it is viewed and when it is approved: they are frozen in
        the same approval (R4). Every other unapproved day is a preview and blocks."""
        lo, hi = H.lookback_window(anchor, week_start_day)
        days = sorted(_span(lo, hi))
        today = (now or tzu.utc_now()).date()
        base = {"window_start": lo.isoformat(), "window_end": hi.isoformat()}
        if hi >= today:
            return {**base, "status": "future", "amount": None, "regular_wages": None, "vacation_pay": None,
                    "issues": [], "preview_days": [], "sources": [], "formula": None, "fingerprint": None,
                    "note": f"The lookback weeks end {hi}; the amount is known after that."}
        issues, preview, sources, flags = [], [], [], []
        emps = Employment.query.filter_by(user_id=user_id, comp_id=comp_id).all()
        if not emps:
            return {**base, "status": "incomplete", "issues": ["No job at this employer."], "amount": None}
        hire = min(e.start_date for e in emps if e.start_date) if any(e.start_date for e in emps) else None
        history_start = self._history_start(comp_id, user_id)
        multi = len(self.stores_at_employer(comp_id, user_id)) > 1
        recs = HolidayEarningsRecord.query.filter(HolidayEarningsRecord.comp_id == comp_id,
                                                  HolidayEarningsRecord.user_id == user_id,
                                                  HolidayEarningsRecord.voided_at.is_(None),
                                                  HolidayEarningsRecord.start_date <= hi,
                                                  HolidayEarningsRecord.end_date >= lo).all()
        regular, vacation = ZERO, ZERO
        covered, vac_covered, doubled = set(), set(), set()
        for r in recs:
            if r.start_date < lo or r.end_date > hi:
                issues.append(f"Verified record {r.external_reference} ({r.start_date}–{r.end_date}) crosses the "
                              f"lookback window {lo}–{hi}. Enter records by work week so they can be counted exactly.")
                continue
            span = _span(r.start_date, r.end_date)
            doubled |= span & vac_covered            # R5: one vacation-pay source per day
            vac_covered |= span
            vacation += Decimal(r.vacation_pay or 0)
            if r.kind == "earnings":
                regular += Decimal(r.regular_wages or 0)
                covered |= span
                sources.append({"kind": "verified record", "reference": r.external_reference,
                                "dates": f"{r.start_date}–{r.end_date}", "regular_wages": _money(r.regular_wages),
                                "vacation_pay": _money(r.vacation_pay)})
            else:
                sources.append({"kind": "verified vacation pay", "reference": r.external_reference,
                                "dates": f"{r.start_date}–{r.end_date}", "vacation_pay": _money(r.vacation_pay)})
        if doubled:
            issues.append(f"Two verified records give vacation pay for {min(doubled)}–{max(doubled)}. Void the duplicate.")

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
        if before_hire:
            # N1: a "verified zero" day can't have hours on it. Punches before the start date mean the
            # start date (or the punch) is wrong: never silently count them as zero.
            pre = sorted({d for _, _, d in self._company_entries(comp_id, user_id, before_hire[0], before_hire[-1])
                          if d in set(before_hire)})
            if pre:
                issues.append(f"Hours are recorded on {pre[0]}" + (f"–{pre[-1]}" if len(pre) > 1 else "") +
                              f", before the employment start date {hire}. Correct the start date (or the punches) "
                              "before holiday pay can be calculated.")
        if missing_days:
            why = ("the store hasn't set the date ProShifts' records start" if history_start is None
                   else f"ProShifts' records start {history_start}")
            issues.append(f"No verified earnings for {missing_days[0]}–{missing_days[-1]} ({why}). Record the "
                          "pre-pilot regular wages and vacation pay with the payroll reference.")

        # ProShifts' own days: approved snapshots (their own frozen rates), this timesheet, or live.
        own_regular, gross_for_vacation = ZERO, ZERO
        own_set = set(own_days)
        entries = [x for x in self._company_entries(comp_id, user_id, lo, hi) if x[2] in own_set]
        live_weeks, odd_weeks, foreign = {}, set(), set()
        for t, loc, d in entries:
            if t.clock_out is None:
                issues.append(f"Entry on {d} has no clock-out; its wages can't be counted yet.")
                continue
            if t.shift_id is None and not shiftless_store(t)[1]:
                issues.append(f"Entry on {d} has no shift, so ProShifts can't tell which store it belongs to. "
                              "Set the employee's primary payroll store before holiday pay can be final.")
                continue
            if not self.is_ontario(loc):
                foreign.add(loc)
            if compliance.policy_facts(loc).week_start_day != week_start_day:
                odd_weeks.add(loc)
            p, snap = self._snapshot_row(t.entry_id, loc, d, user_id)
            row, sheet = (snap if snap else (None, None))
            in_ctx = self._in_ctx(approving, loc, d, user_id)
            if sheet is not None:
                # R6: an approved timesheet is history: its own amounts, never today's rate.
                if not row:
                    issues.append(f"Entry on {d} isn't in the approved timesheet {p.start_date}–{p.end_date} (added "
                                  "after approval). Unapprove and re-approve that timesheet.")
                    continue
                if row.get("regular_wages") is None:
                    issues.append(f"The approved timesheet {p.start_date}–{p.end_date} has no pay amounts for {d} "
                                  "(approved before ProShifts recorded them). Have payroll confirm the wages: move the "
                                  "store's records-start date after it and record verified earnings.")
                    continue
                reg = Decimal(str(row["regular_wages"]))
                ot_pay, prem = Decimal(str(row.get("overtime_pay") or 0)), Decimal(str(row.get("premium_pay") or 0))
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
                if in_ctx:
                    src = "this timesheet (approved together)"
                else:
                    src = "live, not yet approved"
                    preview.append(f"{d.isoformat()} ({_loc_name(loc)})")
            own_regular += reg
            if d not in vac_covered:                  # R5: no percentage where a record gives vacation pay
                gross_for_vacation += reg + ot_pay + prem
            sources.append({"kind": src, "date": d.isoformat(), "entry_id": t.entry_id, "regular_wages": _money(reg)})
        regular += own_regular
        if odd_weeks:
            issues.append(f"Hours at {', '.join(_loc_name(x) for x in sorted(odd_weeks))} use a different work week than "
                          "the pay store. One employer's work week must be confirmed before this amount is final.")
        if foreign:
            issues.append(f"Hours at {', '.join(_loc_name(x) for x in sorted(foreign))} fall under another jurisdiction's "
                          "rules. Have payroll confirm which rules apply.")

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
                        five = self._five_year_check(hire, lo, hi, Decimal(pct))
                        if five:
                            (issues if five[0] else flags).append(five[1])
                        hol, hol_issues, hol_preview = self._holiday_pay_in_window(
                            comp_id, user_id, lo, hi, now, _depth, approving, vac_covered, hire, history_start)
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
        return {**base, "status": status, "regular_wages": _money(regular), "vacation_pay": _money(vacation),
                "amount": _money(amount), "issues": issues, "flags": flags, "preview_days": preview,
                "verified_zero_days": len(before_hire), "sources": sources,
                "formula": (f"(${H.money(regular)} + ${H.money(vacation)}) / 20 = ${amount}" if amount is not None else None),
                "fingerprint": _fingerprint(inputs)}

    @staticmethod
    def _five_year_check(hire, lo, hi, pct):
        """ESA s. 35.2 (PIM Part XI): at least 6% for an entitlement year at the end of which the
        employee has five or more years of employment. (blocking, message) or None."""
        if hire is None or pct >= 6:
            return None
        five = H.add_months(hire, 60)
        if five <= lo:
            return True, (f"This employee reached five years of employment on {five}: vacation pay must be at least 6% "
                          f"(recorded {pct}%). Correct the percentage.")
        if H.add_months(hire, 48) <= hi:
            return False, (f"Five years of employment on {five}: depending on the vacation entitlement year, vacation pay "
                           f"may already be 6% (recorded {pct}%). Confirm with payroll.")
        return None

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

    def _holiday_pay_in_window(self, comp_id, user_id, lo, hi, now, depth, approving=None, vac_covered=frozenset(),
                               hire=None, history_start=None):
        """Public holiday pay payable in [lo, hi] (vacation pay paid each pay is also owed on it, once).
        Frozen amounts first; a part paid by the timesheet these numbers are for counts as final
        (it is approved together, R4); any other decided part is a preview; undecided -> review.
        Days a verified record covers, days before hire and days before ProShifts' records are skipped
        and no entitlement is created for them (R5)."""
        total, issues, preview = ZERO, [], []
        if depth >= 3:
            return total, ["Too many holidays chained in the lookback weeks; have the payroll provider check this one."], preview

        def skip(d):
            return d in vac_covered or (hire and d < hire) or history_start is None or d < history_start
        for hd, name in H.holidays_between(lo, hi):
            if skip(hd):
                continue
            if any(_covers(e, hd) for e in Employment.query.filter_by(user_id=user_id, comp_id=comp_id).all()):
                self.ensure(comp_id, user_id, hd)
        rows = HolidayEntitlement.query.filter(
            HolidayEntitlement.comp_id == comp_id, HolidayEntitlement.user_id == user_id,
            db.or_(HolidayEntitlement.holiday_date.between(lo, hi), HolidayEntitlement.substitute_date.between(lo, hi),
                   HolidayEntitlement.external_pay_date.between(lo, hi))).all()
        for e in rows:
            fr = e.frozen or {}
            if e.external_amount is not None:
                when = e.external_pay_date or e.holiday_date
                if lo <= when <= hi and not skip(when):
                    total += Decimal(e.external_amount)
                continue
            for part, when in (("holiday", e.holiday_date), ("substitute", e.substitute_date)):
                if not when or not (lo <= when <= hi) or skip(when):
                    continue
                if fr.get(part):
                    total += Decimal(fr[part].get("holiday_pay") or 0)
                    continue
                facts, ev = _parse_facts(e), self.evidence(e, now)
                ev["employee_status_unknown"] = self._employment_unknown(e)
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
                                   approving, now, depth + 1)
                if lb.get("amount") is None:
                    issues.append(f"{e.holiday_name} {e.holiday_date} in these lookback weeks has no amount yet.")
                    continue
                total += Decimal(lb["amount"])
                together = self._in_ctx(approving, e.pay_location_id, when, user_id)
                if not together or lb["status"] == "preview":
                    preview += [f"{e.holiday_name} {e.holiday_date} holiday pay (not yet approved)"] + \
                        (lb.get("preview_days") or [])
        return total, issues, preview

    # ── Evaluate one entitlement ──────────────────────────────────────────────────────────────
    def evaluate(self, ent: HolidayEntitlement, approving=None, now=None):
        now = now or tzu.utc_now()
        facts = _parse_facts(ent)
        ev = self.evidence(ent, now)
        ev["employee_status_unknown"] = self._employment_unknown(ent)
        decision = H.decide(ent.holiday_date, facts, ev)
        planned = H.plan(ent.holiday_date, facts, ev)
        wsd = compliance.policy_facts(ent.pay_location_id).week_start_day
        external = ent.external_amount is not None
        decision_actions, flags = ([] if external else list(decision.missing)), []
        out = {"ent_id": ent.ent_id, "user_id": ent.user_id, "name": _name(ent.user_id),
               "comp_id": ent.comp_id, "pay_location_id": ent.pay_location_id,
               "pay_location_name": _loc_name(ent.pay_location_id),
               "holiday_date": ent.holiday_date.isoformat(), "holiday_name": ent.holiday_name,
               "facts": {k: _d(v) for k, v in facts.items()}, "evidence": ev, "decision": decision.as_dict(),
               "planned": planned.as_dict(), "basis": _basis(ent),
               "decided_by": ent.decided_by, "decided_at": _d(ent.decided_at),
               "holiday_component": None, "substitute_component": None,
               "external": ({"amount": _money(ent.external_amount), "reference": ent.external_reference,
                             "pay_date": _d(ent.external_pay_date or ent.holiday_date),
                             "hours_treatment": ent.external_hours_treatment,
                             "by": ent.external_by, "at": _d(ent.external_at)} if external else None)}
        if ev["open_entries_on_holiday"]:
            decision_actions.append("A punch on the holiday has no clock-out; correct it so holiday hours are known.")
        if ev["unassigned_entries_on_holiday"]:
            decision_actions.append("A punch on the holiday has no shift, so its store isn't known. Set the employee's "
                                    "primary payroll store.")
        store, confirmed, how = self.resolve_pay_store(ent.comp_id, ent.user_id, ent.holiday_date)
        out["pay_store_confirmed"] = confirmed
        if not confirmed:
            decision_actions.append("This employee works at more than one store: set their primary payroll store "
                                    "(Hours and overtime → Classification) so holiday pay is paid in one place.")
        elif store != ent.pay_location_id and not self._locked(ent):
            decision_actions.append(f"The primary payroll store for {ent.holiday_date} is {_loc_name(store)}; save the "
                                    "assignment again to move this holiday there.")

        emp_end = self._employment_end(ent)
        if external:
            # R1: the provider amount is public holiday pay for this holiday, paid once, on its pay date,
            # at the pay store. Hours worked that day still need a stated treatment.
            ref = ent.external_reference
            out["holiday_component"] = {"kind": "provider", "pay_date": (ent.external_pay_date or ent.holiday_date).isoformat(),
                                        "holiday_pay": _money(ent.external_amount), "status": "final", "lookback": None,
                                        "reference": ref, "formula": f"payroll provider amount ({ref})", "actions": []}
            if ev["worked_minutes_on_holiday"] > 0 and ent.external_hours_treatment not in HOURS_TREATMENTS:
                decision_actions.append(f"{ev['worked_minutes_on_holiday'] / 60:.2f} hours worked on the holiday: record how "
                                        "the payroll provider pays the hours worked on the holiday (premium or regular rate).")
        else:
            if decision.status == "ready" and decision.holiday_pay:
                lb = self.lookback(ent.comp_id, ent.user_id, ent.holiday_date, wsd, approving, now)
                out["holiday_component"] = {"kind": "holiday_pay", "pay_date": ent.holiday_date.isoformat(), "lookback": lb,
                                            "holiday_pay": lb["amount"], "status": lb["status"], "actions": list(lb["issues"])}
                flags += lb.get("flags", [])
            # R3: the substitute day's terms (and the written statement, due before the holiday) are
            # prepared from the planned arrangement while attendance is still unknown.
            sub_planned = decision.status == "needs_review" and planned.status == "ready" and planned.substitute
            if (decision.status == "ready" and decision.substitute) or sub_planned:
                sub = self._substitute(ent, wsd, approving, now, emp_end)
                sub["planned"] = bool(sub_planned)
                if sub_planned:
                    sub["note"] = ("Planned: payable once attendance on and around the holiday is confirmed. The "
                                   "statement can be given now.")
                out["substitute_component"] = sub
                flags += sub["flags"]
        if (planned.premium_hours if not external else ent.external_hours_treatment == "premium"):
            out["premium_note"] = ("Hours worked on the holiday are paid at 1.5x the regular rate on the timesheet "
                                   "of the store where they were worked, and don't count toward overtime (s. 31).")
        elif planned.regular_hours or (external and ent.external_hours_treatment == "regular"):
            out["regular_note"] = ("Hours worked on the holiday are paid at the regular rate and count toward "
                                   "overtime; the substitute day carries the public holiday pay.")
        out["decision_actions"] = decision_actions
        comp_actions = [a for c in (out["holiday_component"], out["substitute_component"]) if c for a in c.get("actions", [])]
        out["actions"] = decision_actions + comp_actions
        out["flags"] = flags
        out["status"] = self._status(decision, out, ent)
        fr = ent.frozen or {}
        out["frozen"] = fr or None
        out["locked"] = self._locked(ent)
        for part in ("holiday", "substitute"):
            comp = out.get(f"{part}_component")
            if comp and fr.get(part) and comp.get("lookback") and \
                    fr[part].get("fingerprint") and comp["lookback"].get("fingerprint") != fr[part]["fingerprint"]:
                out["flags"].append(f"The {part} pay inputs changed after approval (a correction in the lookback "
                                    "weeks). Reopen and adjust through the normal process.")
        out["holiday_period_id"], out["substitute_period_id"] = ent.holiday_period_id, ent.substitute_period_id
        out["history"] = [{k: v for k, v in h.items() if k != "document"} for h in (ent.history or [])]
        return out

    @staticmethod
    def _employment_unknown(ent):
        """True when the only records say this person's app role is owner: being an employee is
        then a fact to establish, not something the role answers."""
        emps = Employment.query.filter_by(user_id=ent.user_id, comp_id=ent.comp_id).all()
        return bool(emps) and all((e.role.name.lower() if e.role else "") in EMPLOYMENT_UNKNOWN_ROLES for e in emps)

    @staticmethod
    def _status(decision, out, ent):
        if out["decision_actions"]:
            return "needs_review"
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
        """When the employment that covers this holiday ended (None while it continues). Only jobs
        that had started by the holiday and hadn't ended before it count, so a rehire later, on a
        new job record, doesn't erase a termination payout that already fell due (review P07)."""
        emps = Employment.query.filter_by(user_id=ent.user_id, comp_id=ent.comp_id).all()
        covering = [e for e in emps if (e.start_date is None or e.start_date <= ent.holiday_date)
                    and (e.end_date is None or e.end_date >= ent.holiday_date)] or emps
        if any(e.status == "active" and e.end_date is None for e in covering):
            return None
        ends = [e.end_date for e in covering if e.end_date]
        return max(ends) if ends else None

    @staticmethod
    def _statements(ent):
        return [{"version": h.get("version"), "substitute_date": h.get("substitute_date"), "given_on": h.get("given_on"),
                 "by": h.get("by"), "recorded_at": h.get("at"), "superseded": h.get("superseded", False),
                 "sha256": h.get("sha256")}
                for h in (ent.history or []) if h.get("action") == "statement_given"]

    def _substitute(self, ent, wsd, approving, now, emp_end):
        hd = ent.holiday_date
        ext_ok = bool(ent.extension_agreement_date and ent.extension_agreement_date < hd)
        deadline = H.substitute_deadline(hd, ext_ok)
        today = tzu.as_aware_utc(now).astimezone(store_tz(ent.pay_location_id)).date()   # store date (P07)
        sub = {"kind": "substitute", "substitute_date": _d(ent.substitute_date), "deadline": deadline.isoformat(),
               "statement_given_on": _d(ent.statement_given_on), "statements": self._statements(ent),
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
        worked_sub = [t for t, _, _ in self._company_entries(ent.comp_id, ent.user_id, ent.substitute_date,
                                                             ent.substitute_date)]
        if worked_sub:
            sub["actions"].append(f"Hours were recorded on {ent.substitute_date}: the employee worked on the substitute "
                                  "day, which must be a day off with public holiday pay. Move the substitute day or "
                                  "correct the time.")
        lb = self.lookback(ent.comp_id, ent.user_id, ent.substitute_date, wsd, approving, now)
        label = ("scheduled" if ent.substitute_date >= today
                 else "date passed: no hours recorded that day" if not worked_sub else "date passed: hours recorded")
        sub.update(status_label=label, pay_date=ent.substitute_date.isoformat(), lookback=lb, holiday_pay=lb["amount"],
                   status="outstanding" if lb["status"] == "future" else lb["status"])
        sub["actions"] += lb["issues"]
        sub["flags"] += lb.get("flags", [])
        return sub

    # ── Pay period integration ────────────────────────────────────────────────────────────────
    def period_items(self, p: PayPeriod, user_id, approving=True, now=None):
        """Holiday items for this employee on this store's pay period, each with the parts payable
        in it and the blockers that apply to THIS period (R3, R4): a decision for a holiday in the
        period, and the amounts paid in it. A later substitute is reviewed where it is paid.
        `approving` is kept for callers; the timesheet's own days always count as approved together."""
        if not self.is_ontario(p.location_id):
            return []
        ctx = (p.location_id, p.start_date, p.end_date, user_id)
        inside = lambda d: d is not None and p.start_date <= d <= p.end_date  # noqa: E731
        loc_comp = Location.query.get(p.location_id).comp_id
        items = []
        for ent in HolidayEntitlement.query.filter(HolidayEntitlement.user_id == user_id,
                                                   HolidayEntitlement.comp_id == loc_comp).order_by(
                HolidayEntitlement.holiday_date).all():
            in_period = inside(ent.holiday_date)
            pays_here = ent.pay_location_id == p.location_id
            emp_end = self._employment_end(ent)
            ext_in = ent.external_amount is not None and inside(ent.external_pay_date or ent.holiday_date)
            sub_in = inside(ent.substitute_date)
            worked_here = in_period and any(loc == p.location_id for _, loc, _ in
                                            self._company_entries(ent.comp_id, user_id, ent.holiday_date, ent.holiday_date))
            # A payment still owed from before this period may be carried into it (R11), however long
            # ago it was due: no lookback window. Only parts not yet paid in an approved timesheet count.
            maybe_carried = pays_here and (p.period_id in (ent.holiday_period_id, ent.substitute_period_id) or any(
                d < p.start_date for d in self._unpaid_dates(ent, emp_end)))
            if not (worked_here or (pays_here and (in_period or sub_in or ext_in or inside(emp_end) or maybe_carried))):
                continue
            ev = self.evaluate(ent, ctx, now)
            hc, sc = ev["holiday_component"], ev["substitute_component"]
            parts = []
            settled_elsewhere = []
            for part, comp in (("holiday", hc), ("substitute", sc)):
                if not (pays_here and comp) or (part == "substitute" and (comp.get("planned") or not comp.get("pay_date"))):
                    continue
                eff, carried = self.effective_pay_date(ent, part, tzu.parse_date(comp["pay_date"]))
                if not inside(eff):
                    continue
                st = self.settlement(ent.ent_id, part)
                if st and st.period_id != p.period_id:
                    # P01: confirmed paid in another period's export: never offered for payment again.
                    settled_elsewhere.append(part)
                    continue
                parts.append((part, comp, carried))
            if not (parts or worked_here or (pays_here and in_period)):
                continue
            label = f"{ev['name']} — {ev['holiday_name']} {ev['holiday_date']}"
            blockers = []
            decision_here = in_period or sub_in
            # P06: routing (primary payroll store) and holiday-hours questions also block the period
            # that actually pays an amount, carried or not, not only the holiday's own period.
            def _paid_col(part):
                return ent.holiday_period_id if part == "holiday" else ent.substitute_period_id
            pays_now = any(_paid_col(part) in (None, p.period_id) for part, _, _ in parts)
            if (decision_here or pays_now) and ev["status"] not in ("not_owed",):
                if ev["decision_actions"]:
                    blockers += [f"{label}: {a}" for a in ev["decision_actions"]]
                elif decision_here and ev["decision"]["status"] == "needs_review" and ent.external_amount is None:
                    blockers += [f"{label}: {a}" for a in (ev["decision"]["missing"] or ["needs review"])]
            payable = []
            for part, comp, carried in parts:
                already = ent.holiday_period_id if part == "holiday" else ent.substitute_period_id
                lb = comp.get("lookback") or {}
                payable.append({"part": part, "pay_date": comp.get("pay_date"), "holiday_pay": comp.get("holiday_pay"),
                                "status": comp.get("status"), "window_start": lb.get("window_start"),
                                "window_end": lb.get("window_end"), "formula": lb.get("formula") or comp.get("formula"),
                                "fingerprint": lb.get("fingerprint"), "provider_reference": comp.get("reference"),
                                "carried_from": carried.isoformat() if carried else None,
                                "obligation_id": f"{ent.ent_id}:{part}",
                                "due_date": (carried or tzu.parse_date(comp.get("pay_date"))).isoformat()
                                if (carried or comp.get("pay_date")) else None,
                                "carried": carried is not None,
                                "overdue": carried is not None,
                                "already_paid_in_period": already if already and already != p.period_id else None})
                if already and already != p.period_id:
                    continue
                what = "substitute-day pay" if part == "substitute" else "holiday pay"
                blockers += [f"{label} ({what}): {a}" for a in comp.get("actions", [])]
                if comp.get("status") == "future":
                    blockers.append(f"{label} ({what}): its lookback weeks end {lb.get('window_end')}; approve after that.")
                elif comp.get("status") == "preview":
                    days = ", ".join((lb.get("preview_days") or [])[:6])
                    blockers.append(f"{label} ({what}): uses earnings or holiday pay not yet approved in another "
                                    f"timesheet: {days}. Approve those first.")
                elif comp.get("holiday_pay") is None and not comp.get("actions"):
                    blockers.append(f"{label} ({what}): no amount yet.")
            items.append({**ev, "payable": payable, "pays_here": pays_here, "worked_here": worked_here,
                          "blockers": blockers, "settled_elsewhere": settled_elsewhere})
        return items

    @staticmethod
    def _settled_period(loc, d, user_id):
        """The pay period at `loc` containing `d` when it can no longer take a new payment for this
        employee: closed, or their timesheet in it already approved."""
        p = PayPeriod.query.filter(PayPeriod.location_id == loc, PayPeriod.start_date <= d,
                                   PayPeriod.end_date >= d).first()
        if p and (p.status == "closed" or TimesheetApproval.query.filter_by(period_id=p.period_id, user_id=user_id).first()):
            return p
        return None

    def effective_pay_date(self, ent, part, natural):
        """R11: where a not-yet-frozen payment is actually paid. If its natural pay period is
        closed, or the employee's timesheet there is already approved without it, it is carried
        forward to the next period that can take it, never dropped and never added to an
        approved snapshot. Returns (date, carried_from or None)."""
        col = "holiday_period_id" if part == "holiday" else "substitute_period_id"
        if natural is None:
            return natural, None
        if getattr(ent, col):
            frozen = PayPeriod.query.get(getattr(ent, col))
            if frozen and not (frozen.start_date <= natural <= frozen.end_date) and frozen.location_id == ent.pay_location_id:
                return frozen.start_date, natural                  # carried, then approved there
            return natural, None
        # No limit on how many settled periods it passes: pay periods are finite, and a payment
        # still owed must reach the first period that can take it, however late (review, Dec 31).
        cur, hops = natural, 0
        while True:
            p = self._settled_period(ent.pay_location_id, cur, ent.user_id)
            if not p:
                break
            cur, hops = p.end_date + timedelta(days=1), hops + 1
            if hops > 100000:                                  # a corrupt calendar, never a normal case
                raise RuntimeError(f"Pay periods after {natural} don't end; check the pay calendar.")
        return cur, (natural if cur != natural else None)

    @staticmethod
    def _unpaid_dates(ent, emp_end=None):
        """The dates a not-yet-paid part of this entitlement could be due on: holiday, provider pay
        date and employment end for the holiday part; the substitute day for the substitute part."""
        out = []
        if not ent.holiday_period_id:
            out += [ent.holiday_date, ent.external_pay_date, emp_end]
        if not ent.substitute_period_id:
            out.append(ent.substitute_date)
        return [d for d in out if d is not None]

    # ── Obligation lifecycle (independent review, Jan 1 2027: P01-P04) ───────────────────────────
    @staticmethod
    def settlement(ent_id, part):
        """The active confirmation that this obligation was actually paid, if any."""
        return (HolidaySettlement.query.filter_by(ent_id=ent_id, part=part, reversed_at=None)
                .order_by(HolidaySettlement.settle_id.desc()).first())

    @staticmethod
    def current_export(p, obligation_id):
        """The export of closed period `p` made since its latest close that carries this obligation."""
        if not p or p.status != "closed":
            return None
        for e in PayrollExport.query.filter_by(period_id=p.period_id).order_by(PayrollExport.version.desc()).all():
            if p.closed_at and e.created_at < p.closed_at:
                return None                                  # exported before the latest close: stale
            if any(o.get("obligation_id") == obligation_id for o in (e.obligations or [])):
                return e
        return None

    @staticmethod
    def pay_run_deadline(loc, d):
        """The end of the pay period containing `d` at this store, computed without creating rows.
        ProShifts has no payday setting yet, so the period end stands in for the regular pay day:
        an assumption to confirm with payroll (see the report)."""
        from services.pay_period_service import PayPeriodService
        return PayPeriodService().bounds_for(loc, d)[1]

    def deadline_for(self, ent, comp, due):
        """P04: when this payment is due at the latest. Final pay (s. 11(5)): the later of seven
        days after employment ended and the regular pay day of the period it ended in."""
        if comp and comp.get("termination"):
            end = tzu.parse_date(comp["pay_date"])
            return max(end + timedelta(days=7), self.pay_run_deadline(ent.pay_location_id, end))
        return self.pay_run_deadline(ent.pay_location_id, due)

    @staticmethod
    def original_pay_date(ent, part, comp, current):
        """P04: the first pay date ever recorded for this obligation; moving it later keeps this."""
        if comp and comp.get("termination"):
            return current
        for h in ent.history or []:
            if part == "holiday" and h.get("action") == "external":
                return tzu.parse_date(h.get("pay_date")) or ent.holiday_date
            if part == "substitute" and h.get("action") == "substitute" and (h.get("after") or {}).get("substitute_date"):
                return tzu.parse_date(h["after"]["substitute_date"])
        return current

    def reconcile_inventory(self, location_id, as_of):
        """P03: make sure every covered employee has a row for every Ontario holiday from the
        store's records start (its holiday history start, else its earliest job start) to `as_of`,
        so a holiday nobody ever opened still appears. Idempotent (one row per employee and holiday)."""
        row = LaborPolicy.query.get(location_id)
        starts = [e.start_date for e in Employment.query.filter_by(location_id=location_id).all() if e.start_date]
        if row and row.holiday_history_start:
            frm, basis = row.holiday_history_start, "the store's holiday records start"
        elif starts:
            frm, basis = min(starts), "the earliest job start at this store (no records start set)"
        else:
            frm, basis = as_of, "no jobs at this store"
        missing, checked = [], 0
        for hd, _ in H.holidays_between(frm, as_of):
            comp_id, users = self.covered(location_id, hd)
            for uid in users:
                checked += 1
                if self.ensure(comp_id, uid, hd) is None:
                    missing.append({"user_id": uid, "holiday_date": hd.isoformat()})
        return {"checked_from": frm.isoformat(), "checked_to": as_of.isoformat(), "basis": basis,
                "employee_holidays_checked": checked, "complete": not missing, "missing": missing[:20]}

    OWED_LIFECYCLES = ("owed", "approved", "closed_not_exported", "exported", "adjustment_needed")

    def outstanding(self, *, caller_user_id, location_id, as_of=None, now=None, include=None):
        """Every holiday obligation of this pay store not yet confirmed paid or decided not owed,
        whatever its age (P01-P04). Each line has a stable obligation id (entitlement:part) and a
        lifecycle:
          needs_decision · unscheduled (substitute day not set) · planned · scheduled (due later) ·
          owed (due, not in an approved timesheet) · approved · closed_not_exported · exported
          (waiting for confirmation that it was paid) · adjustment_needed · settled (only with
          include=settled).
        Dates are kept apart: original_pay_date (first recorded), due_date (current target),
        deadline (the pay run it belongs to, or final-pay timing), carried (moved past a settled
        period). `overdue` is measured against the deadline, not against a close."""
        from services.pay_period_service import PayPeriodService
        assert_can_view(caller_user_id, location_id)
        if _role(_employment_at(caller_user_id, location_id)) not in APPROVER_ROLES:
            raise PermissionError("Outstanding holiday payments are visible to managers and above at the pay store")
        tz = tzu.location_tz_by_id(location_id)
        if isinstance(as_of, str):
            as_of = tzu.parse_date(as_of)
            if not as_of:
                raise ValueError("as_of must be YYYY-MM-DD")
        as_of = as_of or tzu.local_today(tz)
        if not self.is_ontario(location_id):
            return {"as_of": as_of.isoformat(), "location_id": location_id, "outstanding": [], "total_owed": "0.00",
                    "total_due_now": "0.00", "jurisdiction_supported": False,
                    "inventory": {"complete": False, "basis": "Public holiday pay is calculated for Ontario stores only."}}
        inventory = self.reconcile_inventory(location_id, as_of)
        pps = PayPeriodService()
        p_start, p_end = pps.bounds_for(location_id, as_of)
        rows = []
        for ent in HolidayEntitlement.query.filter(HolidayEntitlement.pay_location_id == location_id,
                                                   HolidayEntitlement.holiday_date <= as_of).order_by(
                HolidayEntitlement.holiday_date, HolidayEntitlement.user_id).all():
            ev = self.evaluate(ent, (location_id, p_start, p_end, ent.user_id), now)
            if ev["status"] == "not_owed":
                continue
            end = self._employment_end(ent)
            base = {"ent_id": ent.ent_id, "user_id": ent.user_id, "name": ev["name"],
                    "holiday_name": ent.holiday_name, "holiday_date": ent.holiday_date.isoformat(),
                    "employment_ended": end.isoformat() if end else None}
            undecided = ent.external_amount is None and (ev["decision_actions"] or ev["decision"]["status"] == "needs_review")
            if undecided and not ent.holiday_period_id:
                dl = self.pay_run_deadline(location_id, ent.holiday_date)
                rows.append({**base, "part": "decision", "obligation_id": f"{ent.ent_id}:decision",
                             "lifecycle": "needs_decision", "status": "needs_decision", "amount": None,
                             "due_date": ent.holiday_date.isoformat(), "original_pay_date": ent.holiday_date.isoformat(),
                             "deadline": dl.isoformat(), "overdue": as_of > dl, "carried": False, "carried_from": None,
                             "due_now": True, "days_outstanding": (as_of - ent.holiday_date).days,
                             "pays_in_period": None,
                             "actions": (ev["decision_actions"] or ev["decision"]["missing"] or [])[:3]})
                continue
            for part, comp, col in (("holiday", ev["holiday_component"], "holiday_period_id"),
                                    ("substitute", ev["substitute_component"], "substitute_period_id")):
                if not comp:
                    continue
                oid = f"{ent.ent_id}:{part}"
                row = {**base, "part": part, "obligation_id": oid, "status": comp.get("status"),
                       "amount": comp.get("holiday_pay"), "carried": False, "carried_from": None,
                       "pays_in_period": None, "settlement": None, "export_version": None,
                       "actions": (comp.get("actions") or [])[:3]}
                if part == "substitute" and comp.get("planned"):
                    row.update(lifecycle="planned", due_date=None, original_pay_date=None, deadline=comp.get("deadline"),
                               overdue=False, due_now=False, days_outstanding=None)
                elif not comp.get("pay_date"):
                    dl = tzu.parse_date(comp.get("deadline"))
                    row.update(lifecycle="unscheduled", due_date=None, original_pay_date=None,
                               deadline=dl.isoformat() if dl else None, overdue=bool(dl and as_of > dl),
                               due_now=bool(dl and as_of > dl), days_outstanding=(as_of - ent.holiday_date).days,
                               actions=(comp.get("actions") or comp.get("flags") or [])[:3])
                else:
                    due = tzu.parse_date(comp["pay_date"])
                    dl = self.deadline_for(ent, comp, due)
                    eff, carried = self.effective_pay_date(ent, part, due)
                    start, stop = pps.bounds_for(location_id, eff)
                    frozen_pid = getattr(ent, col)
                    st = self.settlement(ent.ent_id, part)
                    exp = None
                    if st:
                        approved_amt = ((ent.frozen or {}).get(part) or {}).get("holiday_pay")
                        life = ("adjustment_needed" if frozen_pid and approved_amt is not None and st.amount is not None
                                and Decimal(str(approved_amt)) != st.amount else "settled")
                        row["settlement"] = {"reference": st.reference, "note": st.note,
                                             "settled_on": st.settled_on.isoformat(), "export_version":
                                             PayrollExport.query.get(st.export_id).version, "amount": _money(st.amount)}
                    elif frozen_pid:
                        fp = PayPeriod.query.get(frozen_pid)
                        exp = self.current_export(fp, oid)
                        life = "approved" if fp.status == "open" else ("exported" if exp else "closed_not_exported")
                    elif due > as_of:
                        life = "scheduled"
                    else:
                        life = "owed"
                    if exp:
                        late = exp.created_at.date() > dl
                    else:
                        late = as_of > dl and life not in ("settled", "scheduled")
                    row.update(lifecycle=life, due_date=due.isoformat(),
                               original_pay_date=self.original_pay_date(ent, part, comp, due).isoformat(),
                               deadline=dl.isoformat(), overdue=late, carried=carried is not None,
                               carried_from=carried.isoformat() if carried else None,
                               due_now=due <= as_of and life in self.OWED_LIFECYCLES,
                               days_outstanding=(as_of - due).days,
                               export_version=exp.version if exp else None,
                               pays_in_period={"start_date": start.isoformat(), "end_date": stop.isoformat()})
                if row["lifecycle"] == "settled" and include != "settled":
                    continue
                rows.append(row)

        def total(pred):
            return str(sum((Decimal(r["amount"]) for r in rows if r["amount"] is not None and pred(r)), Decimal("0.00")))
        return {"as_of": as_of.isoformat(), "location_id": location_id, "outstanding": rows,
                "total_owed": total(lambda r: r["lifecycle"] in self.OWED_LIFECYCLES),
                "total_due_now": total(lambda r: r["lifecycle"] in self.OWED_LIFECYCLES and r["due_now"]),
                "inventory": inventory}

    def settle(self, *, caller_user_id, ent_id, data):
        """P01: confirm that an exported holiday payment was actually paid: the provider's payment
        reference, or a note documenting an external settlement. Owners and GMs only."""
        ent = self._get(ent_id, lock=True)
        if _role(_employment_at(caller_user_id, ent.pay_location_id)) not in OWNER_ROLES:
            raise PermissionError("Only an owner or general manager can confirm that a holiday payment was paid")
        part = data.get("part")
        if part not in ("holiday", "substitute"):
            raise ValueError("part must be holiday or substitute")
        pid = ent.holiday_period_id if part == "holiday" else ent.substitute_period_id
        if not pid:
            raise ValueError("This payment isn't in an approved timesheet yet: approve, close and export it first.")
        oid = f"{ent.ent_id}:{part}"
        p = PayPeriod.query.get(pid)
        exp = self.current_export(p, oid)
        if not exp:
            raise ValueError("Close and export the pay period first: a settlement confirms a payment in an export.")
        ref = (data.get("reference") or "").strip()[:500] or None
        note = (data.get("note") or "").strip()[:2000] or None
        if not ref and not note:
            raise ValueError("Give the provider's payment reference, or a note documenting how it was paid.")
        settled_on = tzu.parse_date(data.get("settled_on") or "")
        if not settled_on:
            raise ValueError("settled_on must be YYYY-MM-DD")
        if settled_on > tzu.local_today(store_tz(ent.pay_location_id)):
            raise ValueError("A payment can't be confirmed as made in the future.")
        if self.settlement(ent.ent_id, part):
            raise ValueError("This payment is already confirmed as paid.")
        amount = ((ent.frozen or {}).get(part) or {}).get("holiday_pay")
        st = HolidaySettlement(ent_id=ent.ent_id, part=part, export_id=exp.export_id, period_id=p.period_id,
                               amount=Decimal(str(amount)) if amount is not None else None, reference=ref, note=note,
                               settled_on=settled_on, recorded_by=caller_user_id, recorded_at=datetime.utcnow())
        db.session.add(st)
        ent.history = (ent.history or []) + [{"action": "settled", "part": part, "export_version": exp.version,
                                              "period_id": p.period_id, "amount": amount, "reference": ref,
                                              "note": note, "settled_on": settled_on.isoformat(), "by": caller_user_id,
                                              "at": st.recorded_at.isoformat()}]
        db.session.commit()
        return self.evaluate(ent)

    def _authorize_dated_change(self, caller_user_id, ent, old_dates, new_dates, reason):
        """P05: a change that touches a closed pay period, on the old side (clearing or moving a
        payment away) or the new side, is a late adjustment: owners and GMs only. Changing or
        clearing one already recorded for a closed period also needs a reason."""
        def closed(d):
            return d and PayPeriod.query.filter(PayPeriod.location_id == ent.pay_location_id, PayPeriod.start_date <= d,
                                                PayPeriod.end_date >= d, PayPeriod.status == "closed").first()
        old_closed = [p for p in (closed(d) for d in old_dates) if p]
        hits = old_closed + [p for p in (closed(d) for d in new_dates) if p]
        if not hits:
            return
        if _role(_employment_at(caller_user_id, ent.pay_location_id)) not in OWNER_ROLES:
            p = hits[0]
            raise PermissionError(f"This touches a closed pay period ({p.start_date}–{p.end_date}). Only an owner or "
                                  "general manager can record, change or clear a late adjustment.")
        if old_closed and len((reason or "").strip()) < 5:
            raise ValueError("Give a reason for changing a payment recorded for a closed pay period (it's kept in the "
                             "history).")

    def blocking(self, items):
        """Messages that stop approval of this timesheet (per period: see period_items)."""
        return [b for it in items for b in it.get("blockers", [])]

    @staticmethod
    def _locked(ent):
        fr = ent.frozen or {}
        return bool(fr.get("approvals") or ent.holiday_period_id)

    def freeze(self, p, user_id, items, approval_at):
        """On approval: lock the decision basis of every holiday this timesheet relied on, and
        freeze each payable part to this period, once (R7). Rows are locked FOR UPDATE; if a
        decision changed after the sheet was built, or a part was frozen to another period in the
        meantime, nothing is saved (ConflictError)."""
        for it in items:
            ent = HolidayEntitlement.query.filter_by(ent_id=it["ent_id"]).with_for_update().populate_existing().first()
            if _basis(ent) != it["basis"]:
                raise ConflictError(f"{it['holiday_name']} {it['holiday_date']} for {it['name']} changed while this "
                                    "timesheet was being approved. Nothing was saved: reload and approve again.")
            fr = dict(ent.frozen or {})
            approvals = dict(fr.get("approvals") or {})
            approvals[str(p.period_id)] = {"period_id": p.period_id, "location_id": p.location_id,
                                           "path": it["decision"]["path"], "status": it["status"], "basis": it["basis"],
                                           "worked_here": it["worked_here"], "rule_version": RULE_VERSION,
                                           "at": approval_at.isoformat()}
            fr["approvals"] = approvals
            for pay in it["payable"]:
                col = "holiday_period_id" if pay["part"] == "holiday" else "substitute_period_id"
                current = getattr(ent, col)
                if current and current != p.period_id:
                    if pay["already_paid_in_period"]:
                        continue                       # not counted in this timesheet's total
                    raise ConflictError(f"{it['holiday_name']} {it['holiday_date']} for {it['name']} was just approved in "
                                        "another pay period. Nothing was saved: reload; it is paid there once.")
                setattr(ent, col, p.period_id)
                fr[pay["part"]] = {"period_id": p.period_id, "holiday_pay": pay["holiday_pay"],
                                   "fingerprint": pay.get("fingerprint"), "decision": it["decision"],
                                   "facts": it["facts"], "evidence": it["evidence"], "window_start": pay.get("window_start"),
                                   "window_end": pay.get("window_end"), "formula": pay.get("formula"),
                                   "provider_reference": pay.get("provider_reference"),
                                   "rule_version": RULE_VERSION, "frozen_at": approval_at.isoformat()}
            ent.frozen = fr
            ent.history = (ent.history or []) + [{"action": "frozen", "period_id": p.period_id,
                                                  "at": approval_at.isoformat()}]

    def unfreeze(self, p, user_id, why="unapproved"):
        for ent in HolidayEntitlement.query.filter_by(user_id=user_id).with_for_update().all():
            fr = dict(ent.frozen or {})
            changed = False
            approvals = dict(fr.get("approvals") or {})
            if approvals.pop(str(p.period_id), None) is not None:
                fr["approvals"] = approvals
                changed = True
            for part, col in (("holiday", "holiday_period_id"), ("substitute", "substitute_period_id")):
                if getattr(ent, col) == p.period_id:
                    setattr(ent, col, None)
                    fr.pop(part, None)
                    changed = True
            if changed:
                if not fr.get("approvals"):
                    fr.pop("approvals", None)
                ent.frozen = fr or None
                ent.history = (ent.history or []) + [{"action": "unfrozen", "period_id": p.period_id, "why": why,
                                                      "at": datetime.utcnow().isoformat()}]

    def premium_entry_ids(self, user_id, comp_id, facts_list):
        """Entries worked on an Ontario public holiday whose (planned) arrangement pays them at
        premium; for a provider amount, as the provider says."""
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
            if ent.external_amount is not None:
                if ent.external_hours_treatment == "premium":
                    out |= set(ids)
                continue
            ev = {"worked_minutes_on_holiday": sum(
                sum((e - s).total_seconds() / 60 for s, e, _ in work_spans(f)) for f in facts_list if f.entry_id in ids),
                "last_first": None}
            ev["scheduled_minutes_on_holiday"] = sum(self._shift_minutes(s) for s, _ in
                                                     self._company_shifts(comp_id, user_id, d, d))
            if H.plan(d, _parse_facts(ent), ev).premium_hours:
                out |= set(ids)
        return out

    # ── Reviewer actions (permissions on every call) ──────────────────────────────────────────
    def _get(self, ent_id, lock=False):
        q = HolidayEntitlement.query.filter_by(ent_id=ent_id)
        ent = (q.with_for_update().populate_existing() if lock else q).first()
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
        base = {"location_id": location_id, "start": start.isoformat(), "end": end.isoformat(),
                "can_decide": _role(_employment_at(caller_user_id, location_id)) in APPROVER_ROLES,
                "can_record_earnings": _role(_employment_at(caller_user_id, location_id)) in OWNER_ROLES}
        if not self.is_ontario(location_id):
            return {**base, "holidays": [], "outstanding_substitutes": [], "jurisdiction_supported": False,
                    "note": "Public holiday pay is calculated for Ontario stores only."}
        out = []
        for hd, name in H.holidays_between(start, end):
            comp_id, users = self.covered(location_id, hd)
            rows = [self.ensure(comp_id, u, hd) for u in users]
            items = [self.evaluate(e) for e in rows if e and (e.pay_location_id == location_id)]
            out.append({"holiday_date": hd.isoformat(), "holiday_name": name, "employees": items,
                        "summary": {k: sum(1 for i in items if i["status"] == k)
                                    for k in ("ready", "needs_review", "preview", "upcoming", "not_owed",
                                              "resolved_external")}})
        subs = []
        for e in HolidayEntitlement.query.filter(HolidayEntitlement.pay_location_id == location_id).all():
            if e.substitute_date is None and e.holiday_date < start:
                ev = self.evaluate(e)
                if ev["substitute_component"] and ev["status"] != "resolved_external":
                    subs.append(ev)
        return {**base, "holidays": out, "outstanding_substitutes": subs, "jurisdiction_supported": True}

    def get(self, *, caller_user_id, ent_id):
        ent = self._get(ent_id)
        assert_can_view(caller_user_id, ent.pay_location_id)
        return self.evaluate(ent)

    def _assert_decision_unlocked(self, ent):
        fr = ent.frozen or {}
        pids = sorted({int(k) for k in (fr.get("approvals") or {})} | ({ent.holiday_period_id} if ent.holiday_period_id else set()))
        if not pids:
            return
        periods = [PayPeriod.query.get(x) for x in pids]
        names = ", ".join(f"{_loc_name(q.location_id)} {q.start_date}–{q.end_date}" for q in periods if q)
        if any(q and q.status == "closed" for q in periods):
            raise ValueError(f"This holiday's decision was used in an approved timesheet that is now closed ({names}). "
                             "An owner must reopen it and unapprove that timesheet first.")
        raise ValueError(f"This holiday's decision was used in an approved timesheet ({names}). Unapprove that "
                         "timesheet to change it.")

    def record_decision(self, *, caller_user_id, ent_id, data):
        ent = self._get(ent_id, lock=True)
        assert_can_change(caller_user_id, ent.pay_location_id)
        self._assert_decision_unlocked(ent)
        new = dict(ent.facts or {})
        for k in FACT_KEYS:
            if k not in data:
                continue
            v = data[k]
            if k in CHOICES and v not in CHOICES[k]:
                raise ValueError(f"{k} must be one of {', '.join(str(c) for c in CHOICES[k] if c)}")
            if k in BOOL_FACTS and v is not None and not isinstance(v, bool):
                raise ValueError(f"{k} must be true, false or null")
            if k in DATE_FACTS and v:
                if not tzu.parse_date(v):
                    raise ValueError(f"{k} must be YYYY-MM-DD")
            if isinstance(v, str):
                v = v.strip()[:2000]
            new[k] = v
        for k in DATE_FACTS:
            ref = k.replace("_date", "_ref")
            if new.get(k) and not (new.get(ref) or "").strip():
                raise ValueError(f"Give a reference for the agreement ({ref}): where the signed or electronic copy is kept.")
        ev = self.evidence(ent)
        today = tzu.local_today(store_tz(ent.pay_location_id))
        note = (new.get("note") or "").strip()
        # Contradictions (R2): nothing is confirmed before it has happened.
        if data.get("holiday_work") == "completed" and (today < ent.holiday_date or not ev["holiday_shift_ended"]
                                                         and ev["scheduled_minutes_on_holiday"] > 0):
            raise ValueError("The holiday shift hasn't happened yet: it can't be recorded as completed.")
        if data.get("qualification") == "met" and ev["last_first"] == "pending":
            raise ValueError("The first scheduled day after the holiday hasn't happened yet: the last-and-first rule "
                             "can't be confirmed.")
        # Exceptional decisions need a reason: attendance outcomes, and anything that goes beyond the evidence.
        exceptional = (data.get("is_employee") is False
                       or new.get("qualification") in ("failed", "reasonable_cause")
                       or new.get("holiday_work") in ("reasonable_cause", "no_reasonable_cause")
                       or (data.get("qualification") == "met" and ev["last_first"] != "met")
                       or (data.get("holiday_work") == "completed"
                           and ev["worked_minutes_on_holiday"] < ev["scheduled_minutes_on_holiday"]))
        if exceptional and not note:
            raise ValueError("Explain the attendance decision in the note (what happened and the evidence).")
        before = ent.facts or {}
        ent.facts = new
        ent.decided_by, ent.decided_at = caller_user_id, datetime.utcnow()
        ent.history = (ent.history or []) + [{"action": "decision", "by": caller_user_id, "at": ent.decided_at.isoformat(),
                                              "before": before, "after": new}]
        db.session.commit()
        return self.evaluate(ent)

    def set_substitute(self, *, caller_user_id, ent_id, data):
        ent = self._get(ent_id, lock=True)
        assert_can_change(caller_user_id, ent.pay_location_id)
        if ent.substitute_period_id:
            p = PayPeriod.query.get(ent.substitute_period_id)
            raise ValueError(f"The substitute day was paid in an approved timesheet ({p.start_date}–{p.end_date}). "
                             "Unapprove it to change the substitute day.")
        today = tzu.local_today(store_tz(ent.pay_location_id))
        old_date, old_given = ent.substitute_date, ent.statement_given_on
        before = {"substitute_date": _d(ent.substitute_date), "statement_given_on": _d(ent.statement_given_on),
                  "extension_agreement_date": _d(ent.extension_agreement_date)}
        parsed = {}
        for k in ("substitute_date", "statement_given_on", "extension_agreement_date"):
            if k in data:
                v = tzu.parse_date(data[k]) if data[k] else None
                if data[k] and not v:
                    raise ValueError(f"{k} must be YYYY-MM-DD")
                parsed[k] = v
        new_date = parsed.get("substitute_date", old_date)
        if new_date != old_date:
            self._authorize_dated_change(caller_user_id, ent, [old_date], [new_date], data.get("reason"))
        if new_date is not None and new_date == ent.holiday_date:
            raise ValueError("The substitute day can't be the holiday itself.")
        given = parsed.get("statement_given_on", old_given)
        if "substitute_date" in parsed and new_date != old_date and "statement_given_on" not in parsed:
            given = None                         # R3: a new date needs its statement delivered (again)
        if given and given > today:
            raise ValueError("The statement can't be recorded as given in the future. Record it once it's given.")
        if given and new_date is None:
            raise ValueError("Set the substitute day before recording the statement.")
        if parsed.get("extension_agreement_date") and not (data.get("extension_agreement_ref") or "").strip():
            raise ValueError("Give a reference for the 12-month extension agreement.")
        hist = list(ent.history or [])
        now_iso = datetime.utcnow().isoformat()
        if old_given and (new_date != old_date or given != old_given):
            for h in hist:
                if h.get("action") == "statement_given" and not h.get("superseded"):
                    h["superseded"] = True
        if given and (given != old_given or new_date != old_date):
            # R13: the copy that was given is stored as it was, with a version and a hash; it never
            # changes, even if the substitute day or the template changes later.
            version = 1 + sum(1 for h in hist if h.get("action") == "statement_given")
            doc = self._statement_doc(ent, new_date, given, version)
            hist.append({"action": "statement_given", "version": version, "substitute_date": _d(new_date),
                         "given_on": _d(given), "by": caller_user_id, "at": now_iso,
                         "sha256": hashlib.sha256(doc.encode()).hexdigest(), "document": doc})
        ent.substitute_date, ent.statement_given_on = new_date, given
        if "extension_agreement_date" in parsed:
            ent.extension_agreement_date = parsed["extension_agreement_date"]
        after = {"substitute_date": _d(ent.substitute_date), "statement_given_on": _d(ent.statement_given_on),
                 "extension_agreement_date": _d(ent.extension_agreement_date),
                 "extension_agreement_ref": data.get("extension_agreement_ref")}
        hist.append({"action": "substitute", "by": caller_user_id, "at": now_iso, "before": before, "after": after,
                     "reason": (data.get("reason") or "").strip()[:500] or None})
        ent.history = hist
        db.session.commit()
        return self.evaluate(ent)

    def resolve_external(self, *, caller_user_id, ent_id, data):
        """A payroll provider's amount for public holiday pay replaces ProShifts' calculation (R1):
        one amount, one reference, a pay date (default the holiday) and, if hours were worked on
        the holiday, how the provider pays them. Audited; locked by approval like any decision."""
        ent = self._get(ent_id, lock=True)
        assert_can_change(caller_user_id, ent.pay_location_id)
        self._assert_decision_unlocked(ent)
        old_dates = [ent.external_pay_date or ent.holiday_date] if ent.external_amount is not None else []
        prior = ({"amount": _money(ent.external_amount), "reference": ent.external_reference,
                  "pay_date": _d(ent.external_pay_date or ent.holiday_date)} if ent.external_amount is not None else None)
        reason = (data.get("reason") or "").strip()[:500] or None
        if data.get("amount") in (None, ""):
            self._authorize_dated_change(caller_user_id, ent, old_dates, [], reason)
            before = _money(ent.external_amount)
            ent.external_amount = ent.external_reference = ent.external_by = ent.external_at = None
            ent.external_pay_date = ent.external_hours_treatment = None
            ent.history = (ent.history or []) + [{"action": "external_cleared", "by": caller_user_id,
                                                  "at": datetime.utcnow().isoformat(), "before": before,
                                                  "prior": prior, "reason": reason}]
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
        pay_date = None
        if data.get("pay_date"):
            pay_date = tzu.parse_date(data["pay_date"])
            if not pay_date:
                raise ValueError("pay_date must be YYYY-MM-DD")
            if pay_date < ent.holiday_date or pay_date > H.add_months(ent.holiday_date, 12):
                raise ValueError("pay_date must be on or after the holiday, within 12 months.")
        self._authorize_dated_change(caller_user_id, ent, old_dates, [pay_date or ent.holiday_date], reason)
        treat = data.get("hours_treatment")
        if treat not in (None, "") + HOURS_TREATMENTS:
            raise ValueError("hours_treatment must be premium or regular")
        ent.external_amount, ent.external_reference = amt, ref[:500]
        ent.external_pay_date, ent.external_hours_treatment = pay_date, treat or None
        ent.external_by, ent.external_at = caller_user_id, datetime.utcnow()
        ent.history = (ent.history or []) + [{"action": "external", "by": caller_user_id, "at": ent.external_at.isoformat(),
                                              "amount": str(amt), "reference": ref[:500], "pay_date": _d(pay_date),
                                              "hours_treatment": treat or None, "before": prior, "reason": reason}]
        db.session.commit()
        return self.evaluate(ent)

    def statement_html(self, *, caller_user_id, ent_id, version=None):
        """The written statement. A delivered copy (by version, or the current one) is returned
        exactly as stored when it was given; anything else is a marked DRAFT (R13)."""
        ent = self._get(ent_id)
        assert_can_view(caller_user_id, ent.pay_location_id)
        given = [h for h in (ent.history or []) if h.get("action") == "statement_given" and h.get("document")]
        if version is not None:
            hit = next((h for h in given if h.get("version") == version), None)
            if not hit:
                raise LookupError("No delivered statement with that version")
            return hit["document"]
        current = next((h for h in reversed(given) if not h.get("superseded")
                        and h.get("substitute_date") == _d(ent.substitute_date)
                        and h.get("given_on") == _d(ent.statement_given_on)), None)
        if current:
            return current["document"]
        if not ent.substitute_date:
            raise ValueError("Set the substitute day first.")
        return self._statement_doc(ent, ent.substitute_date, None, None)

    def _statement_doc(self, ent, substitute_date, given_on, version):
        loc = Location.query.get(ent.pay_location_id)
        esc = lambda s: (str(s or "")).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
        if given_on:
            banner = (f"<p class=\"tag\">Delivered copy, version {version}. Given to the employee on "
                      f"{given_on:%A %B %d, %Y}. Kept unchanged by ProShifts.</p>")
            given_row = f"{given_on:%A %B %d, %Y}"
        else:
            banner = ("<p class=\"tag draft\">DRAFT: not yet given. Print it, give it to the employee before the "
                      "holiday, then record the date it was given.</p>")
            given_row = "<span class=\"line\">&nbsp;</span>"
        return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Substitute holiday statement</title>
<style>body{{font:12pt Georgia,serif;max-width:40em;margin:3em auto;line-height:1.5}}td{{padding:.3em 1em .3em 0}}
.line{{border-bottom:1px solid #000;display:inline-block;min-width:12em}}.tag{{font:10pt sans-serif;padding:.4em .6em;border:1px solid #999}}
.draft{{border-color:#b45309;color:#b45309}}@media print{{button{{display:none}}}}</style></head>
<body>{banner}<h2>Written statement: substitute day for a public holiday</h2>
<p>Under the <i>Employment Standards Act, 2000</i> (Ontario), this statement gives the day substituted for a public holiday.</p>
<table><tr><td>Employer / store</td><td>{esc(loc.loc_name)}</td></tr>
<tr><td>Employee</td><td>{esc(_name(ent.user_id))}</td></tr>
<tr><td>Public holiday</td><td>{esc(ent.holiday_name)}, {ent.holiday_date:%A %B %d, %Y}</td></tr>
<tr><td>Substitute day off with public holiday pay</td><td><b>{substitute_date:%A %B %d, %Y}</b></td></tr>
<tr><td>Date this statement was given to the employee</td><td>{given_row}</td></tr></table>
<p>The statement must be given before the public holiday.</p><button onclick="print()">Print</button></body></html>"""

    # ── Primary payroll store (owners and GMs only) ───────────────────────────────────────────
    def _owner_at(self, caller_user_id, location_id):
        if _role(_employment_at(caller_user_id, location_id)) not in OWNER_ROLES:
            raise PermissionError("Only an owner or general manager can do this")

    def list_payroll_stores(self, *, caller_user_id, location_id, user_id):
        assert_can_change(caller_user_id, location_id)
        comp_id = Location.query.get(location_id).comp_id
        if not self.stores_at_employer(comp_id, user_id):
            raise LookupError("Employee not found at this company")
        rows = (PayrollStoreAssignment.query.filter_by(comp_id=comp_id, user_id=user_id)
                .order_by(PayrollStoreAssignment.effective_from).all())
        return {"assignments": [self._assign(a) for a in rows],
                "stores": [{"location_id": x, "name": _loc_name(x)} for x in sorted(self.stores_at_employer(comp_id, user_id))]}

    def set_payroll_store(self, *, caller_user_id, data):
        try:
            location_id, user_id, pay_loc = int(data.get("location_id")), int(data.get("user_id")), int(data.get("pay_location_id"))
        except (TypeError, ValueError):
            raise ValueError("location_id, user_id and pay_location_id are required")
        self._owner_at(caller_user_id, location_id)
        comp_id = Location.query.get(location_id).comp_id
        if pay_loc not in self.stores_at_employer(comp_id, user_id):
            raise LookupError("The employee has no job at that store of this company")
        start = tzu.parse_date(data.get("effective_from") or "")
        if not start:
            raise ValueError("effective_from must be YYYY-MM-DD")
        db.session.execute(db.text("SELECT pg_advisory_xact_lock(:k)"), {"k": 8_000_000 + user_id})
        rows = (PayrollStoreAssignment.query.filter_by(comp_id=comp_id, user_id=user_id)
                .order_by(PayrollStoreAssignment.effective_from).all())
        if any(a.effective_from == start for a in rows):
            raise ValueError(f"An assignment already starts {start}. Choose another date.")
        nxt = next((a for a in rows if a.effective_from > start), None)
        end = nxt.effective_from - timedelta(days=1) if nxt else None
        # Holidays already approved keep their store: refuse a change that would move one.
        for ent in HolidayEntitlement.query.filter(HolidayEntitlement.comp_id == comp_id,
                                                   HolidayEntitlement.user_id == user_id,
                                                   HolidayEntitlement.holiday_date >= start).all():
            if end and ent.holiday_date > end:
                continue
            if ent.pay_location_id != pay_loc and self._locked(ent):
                raise ValueError(f"{ent.holiday_name} {ent.holiday_date} is already in an approved timesheet at "
                                 f"{_loc_name(ent.pay_location_id)}. Start the new store after it, or unapprove first.")
        # R10: approved ordinary earnings keep the store that approved them. A punch with no shift
        # follows the primary payroll store, so a change dated before such a punch in an approved
        # timesheet (at any store of this employer) would move money that is already approved.
        stores = self.stores_at_employer(comp_id, user_id)
        for ap, per in (db.session.query(TimesheetApproval, PayPeriod)
                        .join(PayPeriod, PayPeriod.period_id == TimesheetApproval.period_id)
                        .filter(TimesheetApproval.user_id == user_id, PayPeriod.location_id.in_(stores),
                                PayPeriod.end_date >= start).all()):
            if end and per.start_date > end:
                continue
            ids = {r.get("entry_id") for r in (ap.snapshot or {}).get("entries", [])}
            moved = [t for t in TimeEntry.query.filter(TimeEntry.entry_id.in_(ids or {-1}),
                                                       TimeEntry.shift_id.is_(None)).all()
                     if local_day(t, per.location_id) >= start and (end is None or local_day(t, per.location_id) <= end)
                     and per.location_id != pay_loc]
            if moved:
                raise ValueError(f"Hours on {local_day(moved[0], per.location_id)} are in an approved timesheet at "
                                 f"{_loc_name(per.location_id)} ({per.start_date}–{per.end_date}). Start the new store "
                                 f"after {per.end_date}, or unapprove that timesheet first.")
        for a in rows:
            if a.effective_from < start and (a.effective_to is None or a.effective_to >= start):
                a.effective_to = start - timedelta(days=1)
        a = PayrollStoreAssignment(comp_id=comp_id, user_id=user_id, location_id=pay_loc, effective_from=start,
                                   effective_to=end, note=(data.get("note") or "")[:500] or None,
                                   set_by=caller_user_id, set_at=datetime.utcnow())
        db.session.add(a)
        db.session.flush()
        for ent in HolidayEntitlement.query.filter(HolidayEntitlement.comp_id == comp_id,
                                                   HolidayEntitlement.user_id == user_id,
                                                   HolidayEntitlement.holiday_date >= start).all():
            if (end is None or ent.holiday_date <= end) and ent.pay_location_id != pay_loc and not self._locked(ent):
                ent.history = (ent.history or []) + [{"action": "pay_store", "from": ent.pay_location_id, "to": pay_loc,
                                                      "by": caller_user_id, "at": datetime.utcnow().isoformat()}]
                ent.pay_location_id = pay_loc
        db.session.commit()
        return self._assign(a)

    @staticmethod
    def _assign(a):
        return {"assign_id": a.assign_id, "user_id": a.user_id, "pay_location_id": a.location_id,
                "pay_location_name": _loc_name(a.location_id), "effective_from": a.effective_from.isoformat(),
                "effective_to": _d(a.effective_to), "note": a.note, "set_by": a.set_by, "set_at": _d(a.set_at)}

    # ── Verified earnings records (owners and GMs only) ───────────────────────────────────────
    def _owner_for(self, caller_user_id, comp_id, user_id):
        loc = self.pay_location(user_id, comp_id)
        if loc is None:
            raise LookupError("Employee not found at this company")
        if _role(_employment_at(caller_user_id, loc)) not in OWNER_ROLES:
            raise PermissionError("Only an owner or general manager can record verified earnings")
        return loc

    def list_earnings(self, *, caller_user_id, location_id, user_id):
        """Payroll amounts and references: managers and above at the employee's pay store only (R8)."""
        assert_can_view(caller_user_id, location_id)
        comp_id = Location.query.get(location_id).comp_id
        pay_loc = self.pay_location(user_id, comp_id)
        if pay_loc is None:
            raise LookupError("Employee not found at this company")
        if pay_loc != location_id or _role(_employment_at(caller_user_id, pay_loc)) not in APPROVER_ROLES:
            raise PermissionError("Earnings records are visible to managers and above at the employee's pay store")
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
        # R5: every record carries vacation pay for its dates, so no two active records may overlap,
        # whatever their kind (serialised per employee with an advisory lock).
        db.session.execute(db.text("SELECT pg_advisory_xact_lock(:k)"), {"k": 7_000_000 + user_id})
        clash = HolidayEarningsRecord.query.filter(
            HolidayEarningsRecord.comp_id == comp_id, HolidayEarningsRecord.user_id == user_id,
            HolidayEarningsRecord.voided_at.is_(None),
            HolidayEarningsRecord.start_date <= end, HolidayEarningsRecord.end_date >= start).first()
        if clash:
            raise ValueError(f"These dates overlap record {clash.external_reference}, which already gives vacation pay for "
                             f"{clash.start_date}–{clash.end_date} ({clash.kind.replace('_', ' ')}). Void that one first "
                             "if it's wrong, or enter only the dates it doesn't cover.")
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


def staff_view(items):
    """What an employee sees about their own holidays (R8): no reviewer notes, evidence, history,
    payroll references or internal decisions."""
    out = []
    for it in items or []:
        out.append({"holiday_name": it["holiday_name"], "holiday_date": it["holiday_date"],
                    "label": (it.get("decision") or {}).get("label") or "",
                    "status": "final" if it["status"] in ("ready", "resolved_external", "not_owed") else "in review",
                    "payable": [{"part": p["part"], "pay_date": p["pay_date"], "holiday_pay": p["holiday_pay"]}
                                for p in it.get("payable", []) if not p.get("already_paid_in_period")]})
    return out


def _name(user_id):
    u = AppUser.query.get(user_id)
    return (u.display_name or u.username) if u else None


def _loc_name(loc_id):
    loc = Location.query.get(loc_id) if loc_id else None
    return loc.loc_name if loc else f"store {loc_id}"


def entry_pay(t: TimeEntry, rate: Decimal, overtime_minutes: float, premium: bool, facts=None):
    """Money for one finished entry (Decimal): regular wages (ESA s. 1 sense: excludes overtime
    pay, premium pay and public holiday pay), overtime pay at 1.5x, premium pay at 1.5x. Premium
    hours include their base wage exactly once. Paid eating periods are paid at the regular rate.

    Rounding (payable times): a premium entry is paid on max(actual, payable) minutes, never fewer
    than actually worked (R9). Other entries: regular minutes first, then overtime, never below
    zero (R6). Both are to be confirmed with payroll."""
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
    if premium:
        # R9: the statutory premium (s. 24(2)) is for every hour actually worked. Rounding can add
        # payable time but never removes premium minutes: max(actual, payable). Pending payroll's
        # confirmation of the store's rounding policy.
        ot = ZERO
        prem_min = max(worked, worked + delta)
        reg_min = paid_eating
    else:
        prem_min = ZERO
        ot = min(Decimal(str(overtime_minutes or 0)), worked)
        reg_min = worked - ot + paid_eating + delta
        if reg_min < 0:
            ot = max(ot + reg_min, ZERO)
            reg_min = ZERO
    sixty = Decimal(60)
    return {"regular_minutes": reg_min, "overtime_minutes": ot, "premium_minutes": prem_min,
            "actual_minutes": worked, "payable_minutes": worked + paid_eating + delta,
            "regular_wages": H.money(reg_min / sixty * rate),
            "overtime_pay": H.money(ot / sixty * rate * Decimal("1.5")),
            "premium_pay": H.premium_pay(prem_min, rate)}
