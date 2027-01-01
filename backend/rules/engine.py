# rules/engine.py
"""The deterministic evaluator. Facts in (rules/types.py), a WeekResult out.

Principles (docs/rules-engine/PLAN.md):
- Actual worked time, never scheduled time, for every legal calculation; planned shifts only
  ever produce warnings about what is coming.
- Every boundary (day, week) is the store's local time, so DST days are 23 or 25 hours.
- Breaks are never double counted: eating periods are not hours of work (paid or not); a paid
  rest break at the workplace is (O. Reg. 285/01 s. 1.1).
- No AI, no database, no clock: the same facts always give the same answer.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from rules.jurisdictions import get_ruleset
from rules.types import EmployeeFacts, Finding, PlannedShift, PolicyFacts, WeekResult, WorkFact

Span = Tuple[datetime, datetime, int]      # start, end, entry_id

_DAY = timedelta(hours=24)
UTC = timezone.utc


def _utc(dt: datetime) -> datetime:
    """All arithmetic in UTC: Python subtracts two times in the same zone by wall clock, which
    is an hour off across a DST change."""
    return dt.astimezone(UTC)


def normalize(entry: WorkFact) -> WorkFact:
    return replace(entry, start=_utc(entry.start), end=_utc(entry.end),
                   breaks=tuple(sorted((replace(b, start=_utc(b.start), end=_utc(b.end)) for b in entry.breaks),
                                       key=lambda b: b.start)))


# ── Building blocks ────────────────────────────────────────────────────────────

def work_spans(entry: WorkFact) -> List[Span]:
    """The parts of an entry that are hours of work: clock-in to clock-out minus eating periods.

    Rest breaks stay work, paid or not: O. Reg. 285/01 s. 1.1(1)(b)(ii) deems a rest break other
    than an eating period to be work while the employee must remain at the workplace, which is the
    normal case in a store (pilot QA audit, Dec 2, 2026). Only eating periods come off."""
    entry = normalize(entry)
    spans, cursor = [], entry.start
    for b in sorted(entry.breaks, key=lambda b: b.start):
        if b.kind == "rest":
            continue
        bs, be = max(b.start, entry.start), min(b.end, entry.end)
        if be <= bs:
            continue
        if bs > cursor:
            spans.append((cursor, bs, entry.entry_id))
        cursor = max(cursor, be)
    if entry.end > cursor:
        spans.append((cursor, entry.end, entry.entry_id))
    return spans


def _minutes(a: datetime, b: datetime) -> float:
    return max((_utc(b) - _utc(a)).total_seconds() / 60, 0.0)


def _clip(spans: Iterable[Span], lo: datetime, hi: datetime) -> List[Span]:
    out = []
    for s, e, eid in spans:
        s2, e2 = max(s, lo), min(e, hi)
        if e2 > s2:
            out.append((s2, e2, eid))
    return out


def _longest_free(spans: Sequence[Span], lo: datetime, hi: datetime) -> float:
    """Longest stretch in [lo, hi) with no work, in minutes."""
    cursor, best = lo, 0.0
    for s, e, _ in sorted(_clip(spans, lo, hi)):
        best = max(best, _minutes(cursor, s))
        cursor = max(cursor, e)
    return max(best, _minutes(cursor, hi))


def week_bounds(week_start: date, tz: ZoneInfo) -> Tuple[datetime, datetime]:
    lo = datetime.combine(week_start, time(0), tz)
    hi = datetime.combine(week_start + timedelta(days=7), time(0), tz)
    return _utc(lo), _utc(hi)


def work_week_start(day: date, week_start_day: int) -> date:
    return day - timedelta(days=(day.weekday() - week_start_day) % 7)


def esa_days(spans: Sequence[Span]) -> List[Tuple[datetime, datetime]]:
    """ESA "day" windows: a 24-hour period that starts with the first work after the previous
    day ended (ESA Policy and Interpretation Manual, Part VII). Days never overlap."""
    ordered = sorted(spans)
    days, i = [], 0
    if not ordered:
        return days
    cursor = ordered[0][0]
    while True:
        end = cursor + _DAY
        days.append((cursor, end))
        straddles = any(s < end < e for s, e, _ in ordered)
        if straddles:
            cursor = end
            continue
        later = [s for s, _, _ in ordered if s >= end]
        if not later:
            return days
        cursor = min(later)


def _age_on(birth: date, on: date) -> int:
    return on.year - birth.year - ((on.month, on.day) < (birth.month, birth.day))


# ── The evaluator ──────────────────────────────────────────────────────────────

def evaluate_week(*, employee: EmployeeFacts, policy: PolicyFacts, tz: ZoneInfo, week_start: date,
                  entries: Sequence[WorkFact], history: Sequence[WorkFact] = (),
                  planned: Sequence[PlannedShift] = (), now: Optional[datetime] = None) -> WeekResult:
    """Evaluate one employee's work week.

    entries  finished time entries overlapping this week AND the week before (the two-week rest
             rule and the ESA day chain look back); only findings dated in this week are returned
    history  finished entries from the 28 days before this week (three-hour rule: "regularly works
             more than three hours a day")
    planned  shifts still to be worked this week, for projected-overtime warnings only
    """
    rs = get_ruleset(policy.jurisdiction, week_start)
    cls = employee.classification
    lo, hi = week_bounds(week_start, tz)
    local = lambda dt: dt.astimezone(tz).date().isoformat()  # noqa: E731
    res = WeekResult(user_id=employee.user_id, week_start=week_start.isoformat(),
                     week_end=(week_start + timedelta(days=6)).isoformat(),
                     jurisdiction=rs.code, ruleset_version=rs.version)

    def add(code, severity, title, detail, day, entry_ids=(), **facts):
        src = rs.source(code)
        res.findings.append(Finding(code=code, severity=severity, title=title, detail=detail, date=day,
                                    source=src.citation, source_url=src.url,
                                    entry_ids=sorted(set(entry_ids)), facts=facts))

    entries = sorted((normalize(e) for e in entries), key=lambda e: e.start)
    history = [normalize(e) for e in history]
    planned = [replace(p, start=_utc(p.start), end=_utc(p.end)) for p in planned]
    now = _utc(now) if now else None
    all_spans = [s for e in entries for s in work_spans(e)]
    week_spans = _clip(all_spans, lo, hi)
    in_week = [e for e in entries if e.end > lo and e.start < hi]

    # Totals ---------------------------------------------------------------------------------
    res.worked_minutes = sum(_minutes(s, e) for s, e, _ in week_spans)
    for e in in_week:
        for b in e.breaks:
            bs, be = max(b.start, lo, e.start), min(b.end, hi, e.end)
            m = _minutes(bs, be)
            if b.kind == "eating":
                res.eating_minutes += m
                if b.paid:
                    res.paid_eating_minutes += m
            else:
                res.rest_break_minutes += m
    res.payable_minutes = res.worked_minutes + res.paid_eating_minutes

    # Overtime: hours worked over the threshold, taken from the last hours worked -------------
    threshold = rs.overtime_threshold_hours * 60
    # Overtime follows the law, not a switch: only a confirmed exemption removes it. An
    # "overtime eligible" switch turned off without one is flagged below, never obeyed silently.
    ot_applies = rs.applies("ON.OT.WEEKLY", cls)
    if not ot_applies:
        res.overtime_exempt_reason = f"{cls.replace('_', ' ')} (O. Reg. 285/01 s. 8)"
    running = 0.0
    premium_ids = {x.entry_id for x in entries if x.premium}
    for s, e, eid in sorted(week_spans):
        m = _minutes(s, e)
        if eid in premium_ids:
            res.premium_minutes += m       # ESA s. 31: premium-pay hours are not overtime hours
            continue
        if ot_applies and running + m > threshold:
            over = running + m - max(running, threshold)
            res.overtime_by_entry[eid] = res.overtime_by_entry.get(eid, 0.0) + over
        running += m
    res.overtime_minutes = sum(res.overtime_by_entry.values())
    res.regular_minutes = res.worked_minutes - res.overtime_minutes - res.premium_minutes
    if res.overtime_minutes > 0:
        add("ON.OT.WEEKLY", "info", "Overtime worked",
            f"{res.worked_minutes / 60:.2f} hours worked; {res.overtime_minutes / 60:.2f} hours over "
            f"{rs.overtime_threshold_hours:g} are paid at {rs.overtime_multiplier} times the regular rate.",
            local(hi - timedelta(seconds=1)), res.overtime_by_entry.keys(),
            worked_hours=round(res.worked_minutes / 60, 2), overtime_hours=round(res.overtime_minutes / 60, 2))

    # Classification checks ------------------------------------------------------------------
    if employee.unconfirmed_classification:
        add("ON.CLASS.REVIEW", "warning", "Exemption not confirmed",
            f"Marked {employee.unconfirmed_classification.replace('_', ' ')}, but nobody has confirmed the duties "
            f"meet the legal test. Until a manager confirms it, the full hours, rest and overtime rules apply.",
            local(lo), claimed=employee.unconfirmed_classification)
    if not employee.overtime_eligible and cls == "standard":
        add("ON.CLASS.REVIEW", "warning", "Overtime switched off without an exemption",
            "This employee's overtime switch is off, but no confirmed exemption is recorded. Ontario overtime "
            "still applies and is calculated here.", local(lo), switch="overtime_eligible")

    # ESA days: daily limit + daily rest -------------------------------------------------------
    daily_limit = max(rs.daily_limit_hours, policy.regular_workday_hours or 0,
                      employee.daily_hours_agreement or 0)
    for ds, de in esa_days(all_spans):
        day_spans = _clip(all_spans, ds, de)
        worked = sum(_minutes(s, e) for s, e, _ in day_spans)
        free = _longest_free(all_spans, ds, de)
        in_this_week = lo <= ds < hi
        if in_this_week:
            res.days.append({"start": ds.isoformat(), "date": local(ds), "worked_hours": round(worked / 60, 2),
                             "longest_rest_hours": round(free / 60, 2)})
        if not in_this_week:
            continue
        ids = [eid for _, _, eid in day_spans]
        if rs.applies("ON.HOURS.DAILY", cls) and worked > daily_limit * 60 + 0.5:
            add("ON.HOURS.DAILY", "exception", "Over the daily hours limit",
                f"{worked / 60:.2f} hours worked in the 24 hours from {ds.astimezone(tz):%a %b %d %H:%M}; "
                f"the limit is {daily_limit:g}.", local(ds), ids,
                worked_hours=round(worked / 60, 2), limit_hours=daily_limit)
        # A day that runs past the data we hold (the end of the window is in the future or
        # beyond the facts) can't be judged for rest yet: only judge complete days.
        if rs.applies("ON.REST.DAILY", cls) and (now is None or de <= now) and free < rs.daily_rest_hours * 60 - 0.5:
            add("ON.REST.DAILY", "exception", "Less than 11 hours off in a day",
                f"The longest time off in the 24 hours from {ds.astimezone(tz):%a %b %d %H:%M} was "
                f"{free / 60:.2f} hours; at least {rs.daily_rest_hours:g} consecutive hours are required.",
                local(ds), ids, longest_rest_hours=round(free / 60, 2), required_hours=rs.daily_rest_hours)

    # Weekly limit ------------------------------------------------------------------------------
    weekly_limit = max(rs.weekly_limit_hours, employee.weekly_hours_agreement or 0)
    if rs.applies("ON.HOURS.WEEKLY", cls) and res.worked_minutes > weekly_limit * 60 + 0.5:
        add("ON.HOURS.WEEKLY", "exception", "Over the weekly hours limit",
            f"{res.worked_minutes / 60:.2f} hours worked this week; the limit is {weekly_limit:g} "
            f"without a written or electronic agreement for more.", local(hi - timedelta(seconds=1)),
            [eid for _, _, eid in week_spans], worked_hours=round(res.worked_minutes / 60, 2), limit_hours=weekly_limit)

    # Time between shifts -------------------------------------------------------------------------
    if rs.applies("ON.REST.BETWEEN", cls) and not employee.short_rest_agreement:
        worked_of = {e.entry_id: sum(_minutes(s, t) for s, t, _ in work_spans(e)) for e in entries}
        for prev, nxt in zip(entries, entries[1:]):
            gap = _minutes(prev.end, nxt.start)
            if not (lo <= nxt.start < hi) or gap >= rs.between_shifts_hours * 60:
                continue
            total = worked_of[prev.entry_id] + worked_of[nxt.entry_id]
            if total <= rs.between_shifts_exempt_total_hours * 60:
                continue
            add("ON.REST.BETWEEN", "exception", "Less than 8 hours between shifts",
                f"{gap / 60:.2f} hours off between shifts that total {total / 60:.2f} hours worked.",
                local(nxt.start), [prev.entry_id, nxt.entry_id], gap_hours=round(gap / 60, 2),
                combined_hours=round(total / 60, 2))

    # Weekly / biweekly rest --------------------------------------------------------------------
    if rs.applies("ON.REST.WEEKLY", cls) and week_spans and (now is None or hi <= now):
        free_week = _longest_free(all_spans, lo, hi)
        if free_week < rs.weekly_rest_hours * 60:
            free_two = _longest_free(all_spans, lo - timedelta(days=7), hi)
            if free_two < rs.biweekly_rest_hours * 60:
                add("ON.REST.WEEKLY", "exception", "No 24 hours off this week",
                    f"The longest time off this week was {free_week / 60:.2f} hours, and {free_two / 60:.2f} "
                    f"hours across this and the previous week (48 needed).", local(hi - timedelta(seconds=1)),
                    [eid for _, _, eid in week_spans], longest_rest_hours=round(free_week / 60, 2),
                    two_week_longest_hours=round(free_two / 60, 2))

    # Eating periods ------------------------------------------------------------------------------
    if rs.applies("ON.EAT.PERIOD", cls):
        limit = rs.eating_after_hours * 60
        for e in in_week:
            if not (lo <= e.start < hi):
                continue
            run_start, eaten, worst = e.start, 0.0, 0.0
            for b in sorted(e.breaks, key=lambda b: b.start):
                worst = max(worst, _minutes(run_start, b.start))
                if b.kind != "eating":
                    continue
                eaten += _minutes(b.start, b.end)
                if _minutes(b.start, b.end) >= rs.eating_minutes or (employee.split_eating_agreement and eaten >= rs.eating_minutes):
                    run_start, eaten = b.end, 0.0
            worst = max(worst, _minutes(run_start, e.end))
            if worst > limit + 0.5:
                add("ON.EAT.PERIOD", "exception", "No eating period within 5 hours",
                    f"{worst / 60:.2f} hours worked in a row without a {rs.eating_minutes:g}-minute eating period.",
                    local(e.start), [e.entry_id], longest_run_hours=round(worst / 60, 2))

    # Minimum wage --------------------------------------------------------------------------------
    # The student rate needs proof of age: under 18 on the day worked (ESA s. 23.1(1)). A student
    # with no birth date on file is held to the general rate and flagged.
    student_any = False
    flagged_rates = set()
    if employee.is_student and employee.birth_date is None and in_week:
        add("ON.PAY.STUDENT_AGE", "warning", "Student rate needs a birth date",
            "Marked as a student, but no birth date is on file. The student minimum wage applies only under 18, "
            "so the general minimum wage is used until a birth date is added.", local(lo))
    for e in in_week:
        rate = e.hourly_rate if e.hourly_rate is not None else employee.hourly_rate
        if rate is None:
            continue
        day = e.start.astimezone(tz).date()
        drs = get_ruleset(policy.jurisdiction, day)
        student = (employee.is_student and employee.birth_date is not None
                   and _age_on(employee.birth_date, day) < 18)
        student_any = student_any or student
        floor = drs.student_min_wage if student else drs.general_min_wage
        if rate < floor and (rate, floor) not in flagged_rates:
            flagged_rates.add((rate, floor))
            add("ON.PAY.MIN_WAGE", "exception", "Paid below minimum wage",
                f"${rate} an hour is below the {'student' if student else 'general'} minimum wage of "
                f"${floor} in force on {day.isoformat()}.", day.isoformat(), [e.entry_id],
                rate=str(rate), minimum=str(floor))
    if student_any and res.worked_minutes > rs.student_max_weekly_hours * 60:
        rate = employee.hourly_rate
        if rate is not None and rate < rs.general_min_wage:
            add("ON.PAY.STUDENT_HOURS", "warning", "Student rate may not apply this week",
                f"{res.worked_minutes / 60:.2f} hours worked; the student rate only applies up to "
                f"{rs.student_max_weekly_hours:g} hours in a school week. Confirm it was a school holiday, "
                f"or pay at least ${rs.general_min_wage}.", local(hi - timedelta(seconds=1)),
                [e.entry_id for e in in_week], worked_hours=round(res.worked_minutes / 60, 2))

    # Three-hour rule -------------------------------------------------------------------------------
    daily_hist = {}
    for e in history:
        d = e.start.astimezone(tz).date()
        daily_hist[d] = daily_hist.get(d, 0.0) + sum(_minutes(s, t) for s, t, _ in work_spans(e))
    regularly_over = bool(daily_hist) and (sum(daily_hist.values()) / len(daily_hist)) > rs.three_hour_minimum * 60
    if regularly_over:
        for e in in_week:
            if not e.shift_id or not (lo <= e.start < hi):
                continue
            worked = sum(_minutes(s, t) for s, t, _ in work_spans(e))
            if worked < rs.three_hour_minimum * 60:
                top_up = rs.three_hour_minimum * 60 - worked
                add("ON.PAY.THREE_HOUR", "info", "Three-hour minimum may apply",
                    f"Worked {worked / 60:.2f} hours of a scheduled shift. If the employee was sent home while "
                    f"available, pay {top_up / 60:.2f} more hours at the regular rate, unless the cause was "
                    f"beyond the employer's control.", local(e.start), [e.entry_id],
                    worked_hours=round(worked / 60, 2), top_up_hours=round(top_up / 60, 2))

    # Minimum age -------------------------------------------------------------------------------------
    if employee.birth_date:
        need = rs.min_age.get(policy.workplace_type, rs.min_age.get("other", 14))
        for e in in_week:
            day = e.start.astimezone(tz).date()
            age = _age_on(employee.birth_date, day)
            if age < need:
                add("ON.AGE.MINIMUM", "exception", "Under the minimum working age",
                    f"Age {age} on {day.isoformat()}; the minimum at a {policy.workplace_type} workplace is {need}.",
                    day.isoformat(), [e.entry_id], age=age, minimum_age=need)
                break

    # Projected overtime (warnings from what is still scheduled) ---------------------------------------
    if planned and rs.applies("ON.OT.PROJECTED", cls):
        ahead = sum(max(_minutes(max(p.start, lo), min(p.end, hi)) - p.break_minutes, 0) for p in planned)
        projected = res.worked_minutes + ahead
        if projected > threshold and res.worked_minutes <= threshold:
            add("ON.OT.PROJECTED", "warning", "Heading into overtime",
                f"{res.worked_minutes / 60:.2f} hours worked plus {ahead / 60:.2f} still scheduled = "
                f"{projected / 60:.2f}, over {rs.overtime_threshold_hours:g}.", local(hi - timedelta(seconds=1)),
                worked_hours=round(res.worked_minutes / 60, 2), projected_hours=round(projected / 60, 2))

    res.findings.sort(key=lambda f: (f.date, f.code))
    return res
