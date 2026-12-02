"""Workforce Rules Engine: pure, deterministic Ontario calculations (no database).

Week of Mon 2026-11-02 in America/Toronto. DST ended Sun 2026-11-01 at 02:00 (clocks back).
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from rules.engine import esa_days, evaluate_week, work_spans
from rules.jurisdictions import available, get_ruleset
from rules.types import BreakFact, EmployeeFacts, PlannedShift, PolicyFacts, WorkFact

TZ = ZoneInfo("America/Toronto")
MON = date(2026, 11, 2)
POLICY = PolicyFacts(jurisdiction="CA-ON", week_start_day=0)
_ids = iter(range(1, 10_000))


def at(d, h, m=0):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=TZ)


def shift(d, h1, h2, meal_at=None, meal=30, paid_meal=False, rest=(), end_day=None, rate=None, shift_id=1):
    start, end = at(d, h1), at(end_day or d, h2)
    breaks = []
    if meal_at is not None:
        bs = at(d, *meal_at) if isinstance(meal_at, tuple) else at(d, meal_at)
        breaks.append(BreakFact(bs, bs + timedelta(minutes=meal), "eating", paid_meal))
    for (rh, rm, mins, paid) in rest:
        rs = at(d, rh, rm)
        breaks.append(BreakFact(rs, rs + timedelta(minutes=mins), "rest", paid))
    return WorkFact(entry_id=next(_ids), start=start, end=end, breaks=tuple(breaks), shift_id=shift_id,
                    hourly_rate=Decimal(rate) if rate else None)


def emp(**kw):
    base = dict(user_id=7, hourly_rate=Decimal("20.00"))
    base.update(kw)
    return EmployeeFacts(**base)


def run(entries, employee=None, **kw):
    return evaluate_week(employee=employee or emp(), policy=kw.pop("policy", POLICY), tz=TZ, week_start=MON,
                         entries=entries, **kw)


def codes(res, severity=None):
    return sorted(f.code for f in res.findings if severity is None or f.severity == severity)


def day(n):
    return MON + timedelta(days=n)


# ── Registry and versions ──────────────────────────────────────────────────────

def test_registry_picks_the_version_in_force():
    assert get_ruleset("CA-ON", date(2026, 9, 30)).general_min_wage == Decimal("17.60")
    assert get_ruleset("CA-ON", date(2026, 10, 1)).general_min_wage == Decimal("17.95")
    assert get_ruleset("CA-ON", date(2026, 10, 1)).student_min_wage == Decimal("16.90")
    assert available()[0]["code"] == "CA-ON"
    with pytest.raises(ValueError):
        get_ruleset("CA-QC", MON)


# ── Hours of work and overtime ─────────────────────────────────────────────────

def test_clean_40_hour_week_has_no_findings():
    week = [shift(day(i), 9, 17, meal_at=12, paid_meal=False) for i in range(5)]
    res = run(week)
    assert res.worked_minutes == 5 * 7.5 * 60
    assert res.overtime_minutes == 0
    assert codes(res) == []


def test_overtime_after_44_worked_hours_from_the_last_hours():
    # 5 × 9.5 worked = 47.5 hours (10-hour days with an unpaid 30-minute meal)
    week = [shift(day(i), 8, 18, meal_at=12) for i in range(5)]
    res = run(week, employee=emp(daily_hours_agreement=10))
    assert res.worked_minutes == 47.5 * 60
    assert res.overtime_minutes == pytest.approx(3.5 * 60)
    assert res.regular_minutes == pytest.approx(44 * 60)
    # all overtime falls on Friday, the last hours worked
    assert list(res.overtime_by_entry) == [week[4].entry_id]
    assert "ON.OT.WEEKLY" in codes(res, "info")


def test_exactly_44_hours_is_not_overtime():
    week = [shift(day(i), 8, 17, meal_at=12) for i in range(4)]      # 4 × 8.5 = 34
    week.append(shift(day(4), 7, 17, meal_at=12))                     # + 9.5 … too much; use 10h with 30 m
    week[-1] = shift(day(4), 7, 17, meal_at=12, meal=0)               # 10 h, no meal → 44
    res = run(week, employee=emp(daily_hours_agreement=10))
    assert res.worked_minutes == 44 * 60
    assert res.overtime_minutes == 0


def test_paid_eating_period_is_paid_but_not_hours_worked():
    week = [shift(day(i), 9, 17, meal_at=12, paid_meal=True) for i in range(5)]
    res = run(week)
    assert res.worked_minutes == 5 * 7.5 * 60
    assert res.payable_minutes == 5 * 8 * 60
    assert res.paid_eating_minutes == 150


def test_managers_are_exempt_from_overtime_and_hours_but_keep_eating_periods():
    week = [shift(day(i), 7, 19) for i in range(5)]                   # 60 h, no meals
    res = run(week, employee=emp(classification="manager_supervisor"))
    assert res.overtime_minutes == 0
    assert "O. Reg. 285/01 s. 8" in res.overtime_exempt_reason
    assert "ON.HOURS.WEEKLY" not in codes(res) and "ON.HOURS.DAILY" not in codes(res)
    assert "ON.EAT.PERIOD" in codes(res)


def test_it_professionals_are_exempt_from_eating_periods_too():
    week = [shift(day(i), 7, 19) for i in range(5)]
    assert codes(run(week, employee=emp(classification="it_professional"))) == []


def test_overtime_switch_off_without_exemption_is_flagged_not_obeyed():
    """Pilot QA audit: only a confirmed exemption removes Ontario overtime (O. Reg. 285/01 s. 8).
    An "overtime eligible" switch turned off for a standard employee is flagged, and overtime is
    still calculated."""
    week = [shift(day(i), 8, 18, meal_at=13) for i in range(5)]
    res = run(week, employee=emp(overtime_eligible=False, daily_hours_agreement=10))
    assert res.overtime_minutes == 210 and res.overtime_exempt_reason is None
    review = [f for f in res.findings if f.code == "ON.CLASS.REVIEW"]
    assert len(review) == 1 and review[0].facts["switch"] == "overtime_eligible"


def test_unconfirmed_exemption_is_treated_as_standard_and_flagged():
    week = [shift(day(i), 8, 18, meal_at=13) for i in range(5)]
    res = run(week, employee=emp(classification="standard", unconfirmed_classification="manager_supervisor",
                                 daily_hours_agreement=10))
    assert res.overtime_minutes == 210
    assert [f.facts["claimed"] for f in res.findings if f.code == "ON.CLASS.REVIEW"] == ["manager_supervisor"]


def test_student_rate_needs_a_birth_date_and_age_under_18_on_the_day():
    from datetime import date as _d
    from decimal import Decimal as D
    week = [shift(day(0), 9, 13)]
    no_bd = run(week, employee=emp(is_student=True, hourly_rate=D("16.90")))
    assert {"ON.PAY.STUDENT_AGE", "ON.PAY.MIN_WAGE"} <= set(codes(no_bd))
    minor = run(week, employee=emp(is_student=True, hourly_rate=D("16.90"), birth_date=_d(2010, 1, 1)))
    assert "ON.PAY.MIN_WAGE" not in codes(minor) and "ON.PAY.STUDENT_AGE" not in codes(minor)
    adult = run(week, employee=emp(is_student=True, hourly_rate=D("16.90"), birth_date=_d(2000, 1, 1)))
    assert "ON.PAY.MIN_WAGE" in codes(adult)


def test_daily_limit_and_agreement():
    long_day = [shift(day(0), 8, 18, meal_at=13)]                     # 9.5 h worked, meal on time
    assert codes(run(long_day)) == ["ON.HOURS.DAILY"]
    assert codes(run(long_day, employee=emp(daily_hours_agreement=10))) == []
    regular = PolicyFacts(jurisdiction="CA-ON", week_start_day=0, regular_workday_hours=10)
    assert codes(run(long_day, policy=regular)) == []


def test_weekly_limit_48_and_agreement():
    week = [shift(day(i), 8, 18, meal_at=12) for i in range(6)]       # 57 h
    agreed = emp(daily_hours_agreement=10, weekly_hours_agreement=60)
    res = run(week, employee=agreed)
    assert "ON.HOURS.WEEKLY" not in codes(res)
    assert res.overtime_minutes == pytest.approx(13 * 60)             # agreement never removes overtime
    assert "ON.HOURS.WEEKLY" in codes(run(week, employee=emp(daily_hours_agreement=10)))


# ── Rest periods ───────────────────────────────────────────────────────────────

def test_between_shifts_under_8_hours():
    close = shift(day(0), 15, 23, meal_at=19)                         # 7.5 h
    open_ = shift(day(1), 6, 14, meal_at=10)                          # 7 h off, 7.5 h → 15 total
    res = run([close, open_])
    assert "ON.REST.BETWEEN" in codes(res)
    f = next(f for f in res.findings if f.code == "ON.REST.BETWEEN")
    assert f.facts["gap_hours"] == 7.0 and f.date == day(1).isoformat()


def test_between_shifts_allowed_when_total_13_or_less_or_agreed():
    a = shift(day(0), 6, 10)                                          # 4 h
    b = shift(day(0), 14, 20, meal_at=17)                             # split shift: 4 h off, 5.5 h
    assert "ON.REST.BETWEEN" not in codes(run([a, b]))
    close = shift(day(0), 15, 23, meal_at=19)
    open_ = shift(day(1), 6, 14, meal_at=10)
    assert "ON.REST.BETWEEN" not in codes(run([close, open_], employee=emp(short_rest_agreement=True)))


def test_daily_rest_needs_11_consecutive_hours():
    # 6:00-14:00, back 20:00-24:00: in the 24 h from 6:00 the longest gap is 6 h
    a = shift(day(0), 6, 14, meal_at=10)
    b = WorkFact(entry_id=next(_ids), start=at(day(0), 20), end=at(day(1), 0), shift_id=1)
    res = run([a, b], employee=emp(short_rest_agreement=True))
    assert "ON.REST.DAILY" in codes(res)


def test_weekly_rest_24_hours_or_48_over_two_weeks():
    seven_days = [shift(day(i), 9, 15) for i in range(7)]            # 18 h off each night only
    prev_week_off = []                                                 # previous week empty → 48 h off exists
    assert "ON.REST.WEEKLY" not in codes(run(seven_days + prev_week_off))
    prev = [shift(MON - timedelta(days=7 - i), 9, 15) for i in range(7)]
    assert "ON.REST.WEEKLY" in codes(run(prev + seven_days))


def test_week_in_progress_is_not_judged_for_weekly_rest():
    seven = [shift(day(i), 9, 15) for i in range(7)]
    prev = [shift(MON - timedelta(days=7 - i), 9, 15) for i in range(7)]
    assert "ON.REST.WEEKLY" not in codes(run(prev + seven, now=at(day(6), 16)))


# ── Eating periods ─────────────────────────────────────────────────────────────

def test_no_eating_period_within_five_hours():
    res = run([shift(day(0), 9, 15)])                                 # 6 h straight
    assert codes(res) == ["ON.EAT.PERIOD"]


def test_late_eating_period_still_a_finding():
    res = run([shift(day(0), 9, 17, meal_at=(14, 30))])               # 5.5 h before the meal
    assert "ON.EAT.PERIOD" in codes(res)


def test_split_eating_period_needs_the_agreement():
    two = shift(day(0), 9, 17, meal_at=(11, 30), meal=15)
    two = WorkFact(entry_id=two.entry_id, start=two.start, end=two.end, shift_id=1, breaks=two.breaks + (
        BreakFact(at(day(0), 13, 30), at(day(0), 13, 45), "eating", False),))
    assert "ON.EAT.PERIOD" in codes(run([two]))                       # 15 + 15 without agreement
    assert "ON.EAT.PERIOD" not in codes(run([two], employee=emp(split_eating_agreement=True)))


def test_five_hours_exactly_is_fine():
    assert codes(run([shift(day(0), 9, 14)])) == []


# ── Overnight shifts and daylight saving ───────────────────────────────────────

def test_overnight_shift_splits_across_weeks_by_store_time():
    # Sun Nov 8 22:00 → Mon Nov 9 06:00: 2 hours belong to this week, 6 to the next
    sunday = day(6)
    night = WorkFact(entry_id=next(_ids), start=at(sunday, 22), end=at(sunday + timedelta(days=1), 6),
                     breaks=(BreakFact(at(sunday + timedelta(days=1), 1), at(sunday + timedelta(days=1), 1, 30), "eating", False),),
                     shift_id=1)
    res = run([night])
    assert res.worked_minutes == 120
    nxt = evaluate_week(employee=emp(), policy=POLICY, tz=TZ, week_start=MON + timedelta(days=7), entries=[night])
    assert nxt.worked_minutes == 330


def test_dst_fall_back_night_counts_real_hours():
    # Sat Oct 31 22:00 → Sun Nov 1 06:00 local is 9 real hours (clocks went back at 2:00)
    sat, sun = date(2026, 10, 31), date(2026, 11, 1)
    night = WorkFact(entry_id=next(_ids), start=at(sat, 22), end=at(sun, 6),
                     breaks=(BreakFact(at(sun, 1), at(sun, 1, 30), "eating", False),), shift_id=1)
    res = evaluate_week(employee=emp(), policy=POLICY, tz=TZ, week_start=date(2026, 10, 26), entries=[night])
    assert res.worked_minutes == 8.5 * 60
    assert "ON.HOURS.DAILY" in [f.code for f in res.findings]          # 8.5 > 8


def test_week_starts_on_the_store_setting():
    sunday_policy = PolicyFacts(jurisdiction="CA-ON", week_start_day=6)
    res = evaluate_week(employee=emp(), policy=sunday_policy, tz=TZ, week_start=date(2026, 11, 1),
                        entries=[shift(date(2026, 11, 1), 9, 13)])
    assert res.worked_minutes == 240 and res.week_end == "2026-11-07"


def test_esa_day_windows_chain_from_first_work():
    a = shift(day(0), 9, 17)
    b = shift(day(1), 7, 15)                                          # starts before 24 h from a
    windows = esa_days(work_spans(a) + work_spans(b))
    assert windows[0][0] == at(day(0), 9)
    assert windows[1][0] == at(day(1), 9)                             # b straddles: next day starts at 9:00


# ── Pay ────────────────────────────────────────────────────────────────────────

def test_minimum_wage_uses_the_rate_in_force_that_day():
    sept = WorkFact(entry_id=next(_ids), start=at(date(2026, 9, 30), 9), end=at(date(2026, 9, 30), 13), shift_id=1)
    res = evaluate_week(employee=emp(hourly_rate=Decimal("17.60")), policy=POLICY, tz=TZ,
                        week_start=date(2026, 9, 28), entries=[sept])
    assert "ON.PAY.MIN_WAGE" not in [f.code for f in res.findings]
    october = WorkFact(entry_id=next(_ids), start=at(date(2026, 10, 1), 9), end=at(date(2026, 10, 1), 13), shift_id=1)
    res = evaluate_week(employee=emp(hourly_rate=Decimal("17.60")), policy=POLICY, tz=TZ,
                        week_start=date(2026, 9, 28), entries=[october])
    assert [f.code for f in res.findings] == ["ON.PAY.MIN_WAGE"]


def test_student_rate_and_28_hour_warning():
    student = emp(is_student=True, birth_date=date(2010, 5, 1), hourly_rate=Decimal("16.90"))
    short = [shift(day(i), 16, 20) for i in range(3)]                 # 12 h
    assert codes(run(short, employee=student)) == []
    long = [shift(day(i), 9, 15, meal_at=12) for i in range(6)]       # 33 h
    assert "ON.PAY.STUDENT_HOURS" in codes(run(long, employee=student))
    adult = emp(is_student=True, birth_date=date(2000, 5, 1), hourly_rate=Decimal("16.90"))
    assert "ON.PAY.MIN_WAGE" in codes(run(short, employee=adult))      # over 18: general rate


def test_three_hour_rule_only_for_people_who_regularly_work_longer():
    history = [shift(MON - timedelta(days=d), 9, 15, meal_at=12) for d in range(3, 20, 2)]
    sent_home = [shift(day(1), 9, 11)]
    res = run(sent_home, history=history)
    f = next(f for f in res.findings if f.code == "ON.PAY.THREE_HOUR")
    assert f.severity == "info" and f.facts["top_up_hours"] == 1.0
    short_history = [shift(MON - timedelta(days=d), 9, 11) for d in range(3, 20, 2)]
    assert "ON.PAY.THREE_HOUR" not in codes(run(sent_home, history=short_history))


def test_minimum_age_by_workplace_type():
    fourteen = emp(birth_date=date(2012, 6, 1))
    shift_ = [shift(day(0), 16, 20)]
    assert codes(run(shift_, employee=fourteen)) == []
    kitchen = PolicyFacts(jurisdiction="CA-ON", week_start_day=0, workplace_type="factory")
    assert codes(run(shift_, employee=fourteen, policy=kitchen)) == ["ON.AGE.MINIMUM"]


# ── Warnings and determinism ───────────────────────────────────────────────────

def test_projected_overtime_warning_from_planned_shifts():
    done = [shift(day(i), 8, 17, meal_at=12) for i in range(4)]       # 34 h
    planned = [PlannedShift(at(day(4), 8), at(day(4), 18), 30), PlannedShift(at(day(5), 8), at(day(5), 12), 0)]
    res = run(done, planned=planned, employee=emp(daily_hours_agreement=10))
    assert "ON.OT.PROJECTED" in codes(res, "warning")


def test_same_facts_same_result():
    week = [shift(day(i), 8, 18, meal_at=12) for i in range(5)]
    assert run(week).as_dict() == run(week).as_dict()


def test_every_finding_cites_its_source():
    week = [shift(day(i), 7, 19) for i in range(7)]
    for f in run(week, history=week).findings:
        assert f.source and f.source_url.startswith("https://www.ontario.ca/")


def test_unpaid_rest_break_is_still_hours_worked():
    """O. Reg. 285/01 s. 1.1(1)(b)(ii): a rest break other than an eating period is work while the
    employee must stay at the workplace. Before the pilot QA audit an unpaid rest break was
    taken off hours worked, which undercounted overtime and minimum-wage hours."""
    unpaid = run([shift(day(0), 9, 17, meal_at=13, rest=((11, 0, 15, False),))])
    paid = run([shift(day(0), 9, 17, meal_at=13, rest=((11, 0, 15, True),))])
    assert unpaid.worked_minutes == paid.worked_minutes == 450
