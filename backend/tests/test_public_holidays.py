"""M7: Ontario public holiday pay (ESA Part X). Acceptance tests H01-H10 from the brief, plus the
extra cases it lists. Every expected number below was worked out by hand from the brief, not
copied from the code's output.

Default employee: qualifies, Toronto, CAD 20/hour, Monday-Sunday work week, 44-hour overtime.
"Now" is frozen at 2027-03-01 so every lookback window is complete.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from extensions import db
from models import (Employment, HolidayEarningsRecord, HolidayEntitlement, LaborPolicy, Location, PayPeriod,
                    TimeEntry, TimesheetApproval)
from rules import holidays as H
from services.holiday_service import HolidayService
from services.pay_period_service import PayPeriodService
from utils import timezones as tzu

TOR = ZoneInfo("America/Toronto")
UTC = timezone.utc
NOW = datetime(2027, 3, 1, 17, 0, tzinfo=UTC)
XMAS, BOXING, NYD = date(2026, 12, 25), date(2026, 12, 26), date(2027, 1, 1)


def t(d, h, m=0, tz=TOR):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=tz)


@pytest.fixture
def hw(app, client, world, monkeypatch):
    """World with Toronto stores, weekly Monday periods, every job started 2026-01-01 and
    ProShifts records complete from the given date (set per test)."""
    w = world
    monkeypatch.setattr(tzu, "utc_now", lambda: NOW)
    with app.app_context():
        for loc in (w.loc_a, w.loc_a2, w.loc_b):
            Location.query.get(loc).timezone = "America/Toronto"
        for e in Employment.query.all():
            e.start_date = date(2026, 1, 1)
        db.session.commit()
    for loc, who in ((w.loc_a, w.owner_a), (w.loc_b, w.owner_b)):
        r = client.put("/compliance/policy", json={"location_id": loc, "pay_frequency": "weekly",
                                                   "pay_period_anchor": "2026-11-02"}, headers=w.headers(who))
        assert r.status_code == 200, r.get_json()
    with app.app_context():
        db.session.add(LaborPolicy(location_id=w.loc_a2, jurisdiction="CA-ON", week_start_day=0, workplace_type="other",
                                   pay_frequency="weekly", pay_period_anchor=date(2026, 11, 2)))
        db.session.commit()
    w.client = client
    return w


def history_from(app, w, d, locs=None):
    with app.app_context():
        for loc in (locs or (w.loc_a, w.loc_a2, w.loc_b)):
            LaborPolicy.query.get(loc).holiday_history_start = d
        db.session.commit()


def record(app, w, start, end, regular, vacation, ref="PAY-REF-1", kind="earnings", user=None):
    r = w.client.post("/compliance/holiday-earnings", json={
        "location_id": w.loc_a, "user_id": user or w.staff_a, "kind": kind, "start_date": str(start),
        "end_date": str(end), "regular_wages": regular, "vacation_pay": vacation, "external_reference": ref},
        headers=w.headers(w.owner_a))
    assert r.status_code == 201, r.get_json()
    return r.get_json()


def ent(app, w, hd, user=None):
    with app.app_context():
        e = HolidayService().ensure(w.comp_a, user or w.staff_a, hd)
        return e.ent_id


def decide(w, ent_id, who=None, **facts):
    r = w.client.put(f"/compliance/holidays/{ent_id}/decision", json=facts, headers=w.headers(who or w.manager_a))
    assert r.status_code == 200, r.get_json()
    return r.get_json()


# M7.1: confirming the last-and-first rule beyond the punches on file is an exceptional decision and
# needs a reason (review R2); the rule applies to s. 29 substitute days too (s. 29(4)).
MET = "Worked the last and first scheduled days (payroll records)"
DAY_OFF = dict(ordinary_working_day=True, on_vacation=False, work_arrangement="none", qualification="met", note=MET)
NON_WORKING = dict(ordinary_working_day=False, on_vacation=False, work_arrangement="none", qualification="met", note=MET)
# M7.1 follow-up (R12): the owner is covered; whether they are an employee is recorded, not assumed.
OWNER_NOT_EMPLOYEE = dict(is_employee=False, note="Owner-director, not employed or paid wages (synthetic)")


def xmas_boxing_non_working(app, w, user=None):
    """Dec 25/26 2026 are a Friday and Saturday: for a Monday-Thursday employee, non-working days
    with a substitute day later (s. 29), so no holiday pay lands in the Jan 1 lookback weeks."""
    for hd in (XMAS, BOXING):
        decide(w, ent(app, w, hd, user), **NON_WORKING)


def entry(app, user_id, start, end, shift_loc=None, w=None, rate_loc=None):
    with app.app_context():
        sid = None
        if shift_loc is not None:
            sid = w.shift(shift_loc, start, hours=(end - start).total_seconds() / 3600, assign=[user_id],
                          status="published")
        e = TimeEntry(user_id=user_id, shift_id=sid, clock_in=start, clock_out=end,
                      total_minutes=int((end - start).total_seconds() // 60))
        db.session.add(e)
        db.session.commit()
        return e.entry_id


def sheet(w, d, user=None, loc=None, who=None):
    with w.app.app_context():
        pid = PayPeriodService().period_for(loc or w.loc_a, d).period_id
    r = w.client.get(f"/compliance/pay-periods/{pid}/timesheets/{user or w.staff_a}",
                     headers=w.headers(who or w.owner_a))
    assert r.status_code == 200, r.get_json()
    return pid, r.get_json()["timesheet"]


def approve(w, pid, user=None, expect=200):
    r = w.client.post(f"/compliance/pay-periods/{pid}/approve", json={"user_id": user or w.staff_a},
                      headers=w.headers(w.owner_a))
    assert r.status_code == expect, r.get_json()
    return r.get_json()


def get_ent(w, ent_id):
    r = w.client.get(f"/compliance/holidays/{ent_id}", headers=w.headers(w.manager_a))
    assert r.status_code == 200, r.get_json()
    return r.get_json()


# ── Calendar (pure) ──────────────────────────────────────────────────────────────────────────

def test_calendar_2026_2027_and_canada_day_on_sunday():
    assert H.ontario_holidays(2026) == {
        date(2026, 1, 1): "New Year's Day", date(2026, 2, 16): "Family Day", date(2026, 4, 3): "Good Friday",
        date(2026, 5, 18): "Victoria Day", date(2026, 7, 1): "Canada Day", date(2026, 9, 7): "Labour Day",
        date(2026, 10, 12): "Thanksgiving Day", date(2026, 12, 25): "Christmas Day", date(2026, 12, 26): "Boxing Day"}
    y29 = H.ontario_holidays(2029)
    assert date(2029, 7, 1) not in y29 and y29[date(2029, 7, 2)] == "Canada Day"     # July 1, 2029 is a Sunday
    assert H.holiday_name(date(2027, 3, 26)) == "Good Friday" and H.holiday_name(date(2027, 5, 24)) == "Victoria Day"


def test_calendar_negative_cases():
    # Not ESA holidays: Easter Monday, the August civic holiday, Remembrance Day, Christmas Eve
    for d in (date(2026, 4, 6), date(2026, 8, 3), date(2026, 11, 11), date(2026, 12, 24)):
        assert H.holiday_name(d) is None
    # Weekend holidays don't move (only Canada Day on a Sunday does)
    assert H.holiday_name(date(2027, 12, 25)) == "Christmas Day" and H.holiday_name(date(2027, 12, 27)) is None
    assert H.holiday_name(date(2026, 12, 26)) == "Boxing Day" and H.holiday_name(date(2026, 12, 28)) is None
    assert H.holiday_name(date(2028, 1, 1)) == "New Year's Day" and H.holiday_name(date(2028, 1, 3)) is None


def test_lookback_windows_monday_and_sunday_weeks():
    assert H.lookback_window(XMAS, 0) == (date(2026, 11, 23), date(2026, 12, 20))
    assert H.lookback_window(BOXING, 0) == (date(2026, 11, 23), date(2026, 12, 20))
    assert H.lookback_window(NYD, 0) == (date(2026, 11, 30), date(2026, 12, 27))
    assert H.lookback_window(date(2027, 2, 12), 0) == (date(2027, 1, 11), date(2027, 2, 7))
    assert H.lookback_window(XMAS, 6) == (date(2026, 11, 22), date(2026, 12, 19))      # Sunday work week


def test_money_rounding_and_premium_includes_base_once():
    assert H.public_holiday_pay(Decimal("3200"), Decimal("128")) == Decimal("166.40")
    assert H.public_holiday_pay(Decimal("600"), Decimal("24")) == Decimal("31.20")
    assert H.premium_pay(Decimal(480), Decimal("20")) == Decimal("240.00")
    assert H.public_holiday_pay(Decimal("100.01"), Decimal("0")) == Decimal("5.00")      # 5.0005 -> 5.00


# ── H01: Dec 25 and 26 off, same inputs ──────────────────────────────────────────────────────

def test_h01_christmas_and_boxing_day_two_separate_amounts(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 21))
    record(app, w, date(2026, 11, 23), date(2026, 12, 20), "3200.00", "128.00")
    totals = []
    for hd in (XMAS, BOXING):
        e = decide(w, ent(app, w, hd), **DAY_OFF)
        hc = e["holiday_component"]
        assert (hc["lookback"]["window_start"], hc["lookback"]["window_end"]) == ("2026-11-23", "2026-12-20")
        assert hc["holiday_pay"] == "166.40" and e["status"] == "ready"
        totals.append(Decimal(hc["holiday_pay"]))
    assert sum(totals) == Decimal("332.80")
    _, ts = sheet(w, XMAS)
    assert ts["holiday_pay"] == "332.80" and len([i for i in ts["holidays"] if i["payable"]]) == 2


# ── H02: Jan 1 off, no shift ─────────────────────────────────────────────────────────────────

def test_h02_new_years_day_off_with_no_shift_still_paid_and_listed(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    e = decide(w, ent(app, w, NYD), **DAY_OFF)
    lb = e["holiday_component"]["lookback"]
    assert (lb["window_start"], lb["window_end"]) == ("2026-11-30", "2026-12-27")
    assert lb["formula"] == "($3200.00 + $128.00) / 20 = $166.40" and e["holiday_component"]["holiday_pay"] == "166.40"
    with app.app_context():
        pid = PayPeriodService().period_for(w.loc_a, NYD).period_id
    period = w.client.get(f"/compliance/pay-periods/{pid}", headers=w.headers(w.owner_a)).get_json()
    sam = next(s for s in period["timesheets"] if s["user_id"] == w.staff_a)
    assert sam["entries"] == [] and sam["scheduled_hours"] == 0 and sam["holiday_pay"] == "166.40"
    # A no-shift holiday payment must be approved before the period can close
    for other in (w.staff_a2, w.manager_a):                 # every covered employee is decided
        decide(w, ent(app, w, NYD, other), **NON_WORKING)
    decide(w, ent(app, w, NYD, w.owner_a), **OWNER_NOT_EMPLOYEE)
    r = w.client.post(f"/compliance/pay-periods/{pid}/close", headers=w.headers(w.owner_a))
    assert r.status_code == 400 and "Sam Staff" in r.get_json()["error"]
    approve(w, pid)
    assert w.client.post(f"/compliance/pay-periods/{pid}/close", headers=w.headers(w.owner_a)).status_code == 200
    csv_text = w.client.get(f"/compliance/pay-periods/{pid}/export.csv", headers=w.headers(w.owner_a)).get_data(as_text=True)
    assert "166.40" in csv_text


# ── H03: Jan 1, eight premium hours ──────────────────────────────────────────────────────────

def test_h03_eight_premium_hours_plus_holiday_pay_no_extra_base(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    entry(app, w.staff_a, t(NYD, 9), t(NYD, 17), shift_loc=w.loc_a, w=w)
    decide(w, ent(app, w, NYD), ordinary_working_day=True, on_vacation=False, work_arrangement="required",
           compensation="premium", qualification="met", note=MET)
    _, ts = sheet(w, NYD)
    assert (ts["premium_hours"], ts["regular_hours"], ts["overtime_hours"]) == (8.0, 0.0, 0.0)
    assert (ts["premium_pay"], ts["holiday_pay"], ts["regular_pay"], ts["total_pay"]) == ("240.00", "166.40", "0.00", "406.40")


# ── H04: Jan 1 regular hours, substitute Feb 12 ──────────────────────────────────────────────

def test_h04_regular_hours_then_substitute_paid_once_in_february(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    with app.app_context():
        e = Employment.query.filter_by(user_id=w.staff_a).first()
        e.vacation_pay_method, e.vacation_pay_percent = "each_pay", Decimal("4")
        db.session.commit()
    entry(app, w.staff_a, t(NYD, 9), t(NYD, 17), shift_loc=w.loc_a, w=w)
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, ordinary_working_day=True, on_vacation=False, work_arrangement="agreed",
           work_agreement_date="2026-12-15", work_agreement_ref="Signed form #44", qualification="met", note=MET)
    r = w.client.put(f"/compliance/holidays/{ent_id}/substitute",
                     json={"substitute_date": "2027-02-12", "statement_given_on": "2026-12-20"}, headers=w.headers(w.manager_a))
    assert r.status_code == 200, r.get_json()
    # Jan 11 - Feb 7: 4 weeks x 5 days x 7.5 h at $20 = $3,000; vacation 4% = $120
    for wk in range(4):
        for dd in range(5):
            d = date(2027, 1, 11) + timedelta(weeks=wk, days=dd)
            entry(app, w.staff_a, t(d, 9), t(d, 16, 30), shift_loc=w.loc_a, w=w)
    pid_nyd, ts = sheet(w, NYD)
    assert (ts["regular_pay"], ts["holiday_pay"], ts["premium_pay"], ts["total_pay"]) == ("160.00", "0.00", "0.00", "160.00")
    for wk in range(4):
        pid, _ = sheet(w, date(2027, 1, 11) + timedelta(weeks=wk))
        approve(w, pid)
    pid_feb, feb = sheet(w, date(2027, 2, 12))
    sub = next(i for i in feb["holidays"] if i["payable"])
    lb = sub["substitute_component"]["lookback"]
    assert (lb["window_start"], lb["window_end"], lb["regular_wages"], lb["vacation_pay"]) == \
        ("2027-01-11", "2027-02-07", "3000.00", "120.00")
    assert feb["holiday_pay"] == "156.00" and lb["status"] == "final"
    approve(w, pid_feb)
    # paid once: no other period carries it
    _, nyd_again = sheet(w, NYD)
    assert nyd_again["holiday_pay"] == "0.00"
    with app.app_context():
        assert HolidayEntitlement.query.get(ent_id).substitute_period_id == pid_feb


# ── H05 / H06: overtime interaction ──────────────────────────────────────────────────────────

def _forty_then_nyd(app, w):
    for dd in range(4):                       # Mon Dec 28 - Thu Dec 31, 10 h each
        d = date(2026, 12, 28) + timedelta(days=dd)
        entry(app, w.staff_a, t(d, 8), t(d, 18), shift_loc=w.loc_a, w=w)
    entry(app, w.staff_a, t(NYD, 9), t(NYD, 17), shift_loc=w.loc_a, w=w)


def test_h05_premium_hours_stay_out_of_overtime(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    _forty_then_nyd(app, w)
    decide(w, ent(app, w, NYD), ordinary_working_day=True, on_vacation=False, work_arrangement="required",
           compensation="premium", qualification="met", note=MET)
    _, ts = sheet(w, NYD)
    assert (ts["worked_hours"], ts["regular_hours"], ts["premium_hours"], ts["overtime_hours"]) == (48.0, 40.0, 8.0, 0.0)
    assert (ts["regular_pay"], ts["premium_pay"], ts["holiday_pay"], ts["total_pay"]) == ("800.00", "240.00", "166.40", "1206.40")


def test_h06_substitute_path_hours_count_toward_overtime(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    _forty_then_nyd(app, w)
    ent_id = ent(app, w, NYD)
    e = decide(w, ent_id, ordinary_working_day=True, on_vacation=False, work_arrangement="agreed",
               work_agreement_date="2026-12-10", work_agreement_ref="Email 2026-12-10", qualification="met", note=MET)
    assert e["decision"]["path"] == "S27_SUBSTITUTE"
    _, ts = sheet(w, NYD)
    assert (ts["worked_hours"], ts["regular_hours"], ts["overtime_hours"], ts["premium_hours"]) == (48.0, 44.0, 4.0, 0.0)
    assert (ts["regular_pay"], ts["overtime_pay"], ts["holiday_pay"], ts["total_pay"]) == ("880.00", "120.00", "0.00", "1000.00")
    assert get_ent(w, ent_id)["substitute_component"]["status"] == "outstanding"     # still payable later


# ── H07: four of eight agreed holiday hours ──────────────────────────────────────────────────

def _h07(app, w):
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    with app.app_context():
        sid = w.shift(w.loc_a, t(NYD, 9), hours=8, assign=[w.staff_a], status="published")
        db.session.add(TimeEntry(user_id=w.staff_a, shift_id=sid, clock_in=t(NYD, 9), clock_out=t(NYD, 13), total_minutes=240))
        db.session.commit()
    return ent(app, w, NYD)


AGREED_PREMIUM = dict(ordinary_working_day=True, on_vacation=False, work_arrangement="agreed",
                      work_agreement_date="2026-12-10", work_agreement_ref="Form #7", compensation="premium",
                      premium_agreement_date="2026-12-10", premium_agreement_ref="Form #7", qualification="met", note=MET)


def test_h07_failure_without_cause_premium_only(app, hw):
    w = hw
    ent_id = _h07(app, w)
    decide(w, ent_id, **{**AGREED_PREMIUM, "holiday_work": "no_reasonable_cause", "note": "Left at 1 pm without notice"})
    _, ts = sheet(w, NYD)
    assert (ts["premium_pay"], ts["holiday_pay"], ts["total_pay"]) == ("120.00", "0.00", "120.00")


def test_h07_reasonable_cause_keeps_premium_option(app, hw):
    w = hw
    ent_id = _h07(app, w)
    decide(w, ent_id, **{**AGREED_PREMIUM, "holiday_work": "reasonable_cause", "note": "Sent home sick, doctor's note #12"})
    _, ts = sheet(w, NYD)
    assert (ts["premium_pay"], ts["holiday_pay"], ts["total_pay"]) == ("120.00", "166.40", "286.40")


def test_h07_unknown_cause_requires_review_and_blocks_approval(app, hw):
    w = hw
    ent_id = _h07(app, w)
    e = decide(w, ent_id, **AGREED_PREMIUM)
    assert e["status"] == "needs_review" and any("reasonable cause" in a for a in e["actions"])
    pid, ts = sheet(w, NYD)
    assert ts["holiday_blockers"]
    r = approve(w, pid, expect=400)
    assert "Public holiday pay needs review" in r["error"]


# ── H08: new hire ────────────────────────────────────────────────────────────────────────────

def test_h08_new_hire_with_complete_records(app, hw):
    w = hw
    history_from(app, w, date(2026, 11, 1))
    with app.app_context():
        e = Employment.query.filter_by(user_id=w.staff_a).first()
        e.start_date, e.vacation_pay_method, e.vacation_pay_percent = date(2026, 12, 7), "each_pay", Decimal("4")
        db.session.commit()
    for d in (date(2026, 12, 7), date(2026, 12, 9), date(2026, 12, 14), date(2026, 12, 16), date(2026, 12, 21)):
        entry(app, w.staff_a, t(d, 10), t(d, 16), shift_loc=w.loc_a, w=w)            # 5 x 6 h = $600
    xmas_boxing_non_working(app, w)
    e = decide(w, ent(app, w, NYD), **DAY_OFF)
    lb = e["holiday_component"]["lookback"]
    assert (lb["regular_wages"], lb["vacation_pay"], lb["amount"]) == ("600.00", "24.00", "31.20")
    assert lb["verified_zero_days"] == 7                                             # Nov 30 - Dec 6: before hire


def test_h08_unknown_pre_pilot_pay_requests_review(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 7))                     # Nov 30 - Dec 6 not in ProShifts, no record
    with app.app_context():
        e = Employment.query.filter_by(user_id=w.staff_a).first()
        e.vacation_pay_method, e.vacation_pay_percent = "each_pay", Decimal("4")
        db.session.commit()
    e = decide(w, ent(app, w, NYD), **DAY_OFF)
    assert e["status"] == "needs_review" and e["holiday_component"]["holiday_pay"] is None
    assert any("No verified earnings for 2026-11-30–2026-12-06" in a for a in e["actions"])


# ── H09: overnight shifts belong to their start day ──────────────────────────────────────────

def test_h09_overnight_shifts_start_day_policy(app, hw):
    w = hw
    entry(app, w.staff_a, t(date(2026, 12, 24), 23), t(XMAS, 7), shift_loc=w.loc_a, w=w)
    entry(app, w.staff_a, t(XMAS, 23), t(BOXING, 7), shift_loc=w.loc_a, w=w)
    with app.app_context():
        svc = HolidayService()
        xmas = svc.evidence(svc.ensure(w.comp_a, w.staff_a, XMAS), NOW)
        boxing = svc.evidence(svc.ensure(w.comp_a, w.staff_a, BOXING), NOW)
    assert xmas["worked_minutes_on_holiday"] == 480 and boxing["worked_minutes_on_holiday"] == 0


# ── H10: two stores, one employer; another employer excluded ─────────────────────────────────

def test_h10_two_stores_one_amount_other_employer_excluded(app, hw):
    w = hw
    history_from(app, w, date(2026, 11, 1))
    with app.app_context():
        role_up = w._role(w.loc_a2, "Barista")
        db.session.add(Employment(user_id=w.staff_a, comp_id=w.comp_a, location_id=w.loc_a2, role_id=role_up,
                                  status="active", hourly_rate=20, start_date=date(2026, 1, 1),
                                  vacation_pay_method="each_pay", vacation_pay_percent=Decimal("4")))
        role_b = w._role(w.loc_b, "Server")
        db.session.add(Employment(user_id=w.staff_a, comp_id=w.comp_b, location_id=w.loc_b, role_id=role_b,
                                  status="active", hourly_rate=30, start_date=date(2026, 1, 1),
                                  vacation_pay_method="each_pay", vacation_pay_percent=Decimal("4")))
        e = Employment.query.filter_by(user_id=w.staff_a, location_id=w.loc_a).first()
        e.vacation_pay_method, e.vacation_pay_percent = "each_pay", Decimal("4")
        db.session.commit()
    # 4 days x 10 h a week (40 h, no overtime): 9 days Downtown = $1,800, 7 days Uptown = $1,400.
    # Bistro B (another employer): Fridays and Saturdays at $30 - must not count.
    slots = [date(2026, 11, 30) + timedelta(weeks=k, days=dd) for k in range(4) for dd in range(4)]
    for i, d in enumerate(slots):
        entry(app, w.staff_a, t(d, 8), t(d, 18), shift_loc=w.loc_a if i < 9 else w.loc_a2, w=w)
    for k in range(3):
        for dd in (4, 5):
            d = date(2026, 11, 30) + timedelta(weeks=k, days=dd)
            entry(app, w.staff_a, t(d, 8), t(d, 18), shift_loc=w.loc_b, w=w)
    # M7.1: two stores at one employer: the primary payroll store is confirmed explicitly (R8)
    r = w.client.post("/compliance/payroll-stores", json={"location_id": w.loc_a, "user_id": w.staff_a,
                                                          "pay_location_id": w.loc_a, "effective_from": "2026-01-01"},
                      headers=w.headers(w.owner_a))
    assert r.status_code == 200, r.get_json()
    xmas_boxing_non_working(app, w)
    e = decide(w, ent(app, w, NYD), **DAY_OFF)
    lb = e["holiday_component"]["lookback"]
    assert (lb["regular_wages"], lb["vacation_pay"], lb["amount"]) == ("3200.00", "128.00", "166.40")
    assert e["pay_store_confirmed"] and not any("primary payroll store" in a for a in e["actions"])
    assert e["status"] == "preview"                                   # live, unapproved weeks: preview
    with app.app_context():
        assert HolidayEntitlement.query.filter_by(comp_id=w.comp_a, user_id=w.staff_a, holiday_date=NYD).count() == 1
        assert HolidayEntitlement.query.get(e["ent_id"]).pay_location_id == w.loc_a
    with app.app_context():
        mgr_up = w._user("up.mgr@a.test", "Uma Uptown", w.comp_a, w.loc_a2, w._role(w.loc_a2, "Manager"), rate=25)
        db.session.commit()
    _, uptown = sheet(w, NYD, loc=w.loc_a2, who=mgr_up)
    assert uptown["holiday_pay"] == "0.00"                                            # paid once, at Downtown


# ── Eligibility and paths ────────────────────────────────────────────────────────────────────

def test_non_working_day_substitute_or_pay_with_agreement(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    ent_id = ent(app, w, NYD)
    e = decide(w, ent_id, ordinary_working_day=False, on_vacation=False, work_arrangement="none")
    assert e["status"] == "needs_review" and e["decision"]["path"] is None          # s. 29(4): rule first (M7.1)
    e = decide(w, ent_id, qualification="met", note=MET)
    assert e["decision"]["path"] == "S29_SUBSTITUTE" and e["holiday_component"] is None
    assert e["substitute_component"]["status"] == "outstanding"
    e = decide(w, ent_id, pay_instead_agreement_date="2026-12-20", pay_instead_agreement_ref="Email #3")
    assert e["decision"]["path"] == "S29_PAY_INSTEAD" and e["holiday_component"]["holiday_pay"] == "166.40"


def test_required_work_not_allowed_on_non_working_day(app, hw):
    w = hw
    e = decide(w, ent(app, w, NYD), ordinary_working_day=False, on_vacation=False, work_arrangement="required",
               compensation="premium")
    assert e["status"] == "needs_review" and any("s. 28" in a for a in e["actions"])


def test_missed_adjacent_shift_reasonable_cause_failed_and_missing_punch(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    with app.app_context():
        w.shift(w.loc_a, t(date(2026, 12, 31), 9), hours=8, assign=[w.staff_a], status="published")   # last before: no punch
        w.shift(w.loc_a, t(date(2027, 1, 2), 9), hours=8, assign=[w.staff_a], status="published")
    entry(app, w.staff_a, t(date(2027, 1, 2), 9), t(date(2027, 1, 2), 17))
    ent_id = ent(app, w, NYD)
    facts = dict(ordinary_working_day=True, on_vacation=False, work_arrangement="none")
    e = decide(w, ent_id, **facts)
    assert e["evidence"]["last_first"] == "unclear" and e["status"] == "needs_review"     # missing punch never denies
    assert e["holiday_component"] is None and e["decision"]["status"] == "needs_review"
    bad = w.client.put(f"/compliance/holidays/{ent_id}/decision", json={"qualification": "failed"},
                       headers=w.headers(w.manager_a))
    assert bad.status_code == 400                                                           # needs an explanation
    e = decide(w, ent_id, qualification="reasonable_cause", note="Bereavement leave, s. 50.0.3")
    assert e["holiday_component"]["holiday_pay"] == "166.40"
    e = decide(w, ent_id, qualification="failed", note="No call, no show on Dec 31; confirmed with employee")
    assert e["status"] == "not_owed" and e["decision"]["path"] == "NOT_QUALIFIED"


def test_future_first_shift_is_pending_not_denied(app, hw, monkeypatch):
    w = hw
    monkeypatch.setattr(tzu, "utc_now", lambda: datetime(2027, 1, 1, 20, tzinfo=UTC))
    with app.app_context():
        w.shift(w.loc_a, t(date(2026, 12, 31), 9), hours=8, assign=[w.staff_a], status="published")
        w.shift(w.loc_a, t(date(2027, 1, 4), 9), hours=8, assign=[w.staff_a], status="published")
    entry(app, w.staff_a, t(date(2026, 12, 31), 9), t(date(2026, 12, 31), 17))
    e = decide(w, ent(app, w, NYD), ordinary_working_day=True, on_vacation=False, work_arrangement="none")
    assert e["evidence"]["last_first"] == "pending" and e["status"] == "needs_review"
    assert e["decision"]["path"] is None                                                   # not NOT_QUALIFIED


def test_both_adjacent_days_worked_qualifies_automatically(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    for d in (date(2026, 12, 31), date(2027, 1, 2)):
        entry(app, w.staff_a, t(d, 9), t(d, 17), shift_loc=w.loc_a, w=w)
    e = decide(w, ent(app, w, NYD), ordinary_working_day=True, on_vacation=False, work_arrangement="none")
    assert e["evidence"]["last_first"] == "met" and e["holiday_component"]["holiday_pay"] == "166.40"


def test_late_statement_and_extension_limits(app, hw):
    w = hw
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **NON_WORKING)
    put = lambda **b: w.client.put(f"/compliance/holidays/{ent_id}/substitute", json=b, headers=w.headers(w.manager_a))  # noqa: E731
    e = put(substitute_date="2027-01-15", statement_given_on="2027-01-02").get_json()
    assert any("not before the holiday" in f for f in e["flags"])                      # late notice flagged, pay kept
    e = put(substitute_date="2027-05-03").get_json()                                    # past Apr 1 limit
    assert e["substitute_component"]["deadline"] == "2027-04-01" and any("after the limit" in a for a in e["actions"])
    e = put(extension_agreement_date="2026-12-20", extension_agreement_ref="Signed 12-mo agreement").get_json()
    assert e["substitute_component"]["deadline"] == "2028-01-01" and not any("after the limit" in a for a in e["actions"])
    e = put(extension_agreement_date="2027-01-05", extension_agreement_ref="Signed late").get_json()
    assert e["substitute_component"]["deadline"] == "2027-04-01" and any("on or after the holiday" in f for f in e["flags"])


def test_employment_ends_before_substitute_day_flags_final_pay(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **NON_WORKING)
    w.client.put(f"/compliance/holidays/{ent_id}/substitute", json={"substitute_date": "2027-02-19",
                                                                   "statement_given_on": "2026-12-20"},
                 headers=w.headers(w.manager_a))
    with app.app_context():
        e = Employment.query.filter_by(user_id=w.staff_a).first()
        e.status, e.end_date = "inactive", date(2027, 1, 22)
        db.session.commit()
    e = get_ent(w, ent_id)
    sub = e["substitute_component"]
    assert sub["termination"] and sub["pay_date"] == "2027-01-22" and sub["holiday_pay"] == "166.40"
    assert sub["lookback"]["window_start"] == "2026-11-30"                         # anchored to the actual holiday
    assert any("ss. 32, 11(5)" in f for f in e["flags"])
    _, ts = sheet(w, date(2027, 1, 22))
    assert ts["holiday_pay"] == "166.40"


def test_room_and_board_and_exemption_route_to_review(app, hw):
    w = hw
    ent_id = ent(app, w, NYD)
    e = decide(w, ent_id, **DAY_OFF, room_and_board=True)
    assert e["status"] == "needs_review" and any("Room and board" in a for a in e["actions"])
    r = w.client.put(f"/compliance/holidays/{ent_id}/external", json={"amount": "171.25", "reference": "ADP calc 991"},
                     headers=w.headers(w.manager_a))
    assert r.status_code == 200 and r.get_json()["status"] == "resolved_external"


# ── Lookback integrity ───────────────────────────────────────────────────────────────────────

def test_rate_change_after_approval_doesnt_move_holiday_pay(app, hw):
    w = hw
    history_from(app, w, date(2026, 11, 1))
    with app.app_context():
        e = Employment.query.filter_by(user_id=w.staff_a).first()
        e.vacation_pay_method, e.vacation_pay_percent = "each_pay", Decimal("4")
        db.session.commit()
    for wk in range(4):
        for dd in range(4):                                                            # Mon-Thu, 10 h
            d = date(2026, 11, 30) + timedelta(weeks=wk, days=dd)
            entry(app, w.staff_a, t(d, 8), t(d, 18), shift_loc=w.loc_a, w=w)          # 160 h x $20 = $3,200
    ent_id = ent(app, w, NYD)
    e = decide(w, ent_id, **DAY_OFF)
    # Christmas and Boxing Day fall in the Jan 1 lookback weeks: vacation pay (4% each pay) is also owed
    # on their holiday pay, so they must be decided first.
    assert e["status"] == "needs_review" and any("Christmas Day 2026-12-25 falls in these lookback weeks" in a
                                                  for a in e["actions"])
    for hd in (XMAS, BOXING):
        decide(w, ent(app, w, hd), **DAY_OFF)
    # Dec 25/26: window Nov 23 - Dec 20 has 3 weeks x 40 h = $2,400 + 4% = $96 -> $124.80 each.
    # Jan 1: ($3,200 + 4% x ($3,200 + 2 x $124.80)) / 20 = ($3,200 + $137.98) / 20 = $166.90
    e = get_ent(w, ent_id)
    assert e["status"] == "preview" and e["holiday_component"]["holiday_pay"] == "166.90"   # live, marked preview
    for wk in range(4):
        pid, _ = sheet(w, date(2026, 11, 30) + timedelta(weeks=wk))
        approve(w, pid)
    with app.app_context():
        Employment.query.filter_by(user_id=w.staff_a).first().hourly_rate = Decimal("25")
        db.session.commit()
    e = get_ent(w, ent_id)
    assert e["status"] == "ready" and e["holiday_component"]["holiday_pay"] == "166.90"     # frozen snapshots


def test_corrected_punch_in_lookback_after_approval_is_flagged(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00", ref="R-1")
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **DAY_OFF)
    pid, ts = sheet(w, NYD)
    approve(w, pid)
    # the payroll provider corrects the pre-pilot record: void and re-enter
    rec_id = HolidayEarningsRecord.query.with_session(db.session).first().record_id if False else None
    with app.app_context():
        rec_id = HolidayEarningsRecord.query.filter_by(external_reference="R-1").one().record_id
    v = w.client.post(f"/compliance/holiday-earnings/{rec_id}/void", json={"reason": "Corrected by provider"},
                      headers=w.headers(w.owner_a))
    assert v.status_code == 200
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3300.00", "132.00", ref="R-2")
    e = get_ent(w, ent_id)
    assert e["frozen"]["holiday"]["holiday_pay"] == "166.40"                           # what was approved stays
    assert any("changed after approval" in f for f in e["flags"])


def test_earnings_import_rules(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 6), "800.00", "32.00", ref="W1")
    over = w.client.post("/compliance/holiday-earnings", json={
        "location_id": w.loc_a, "user_id": w.staff_a, "start_date": "2026-12-06", "end_date": "2026-12-13",
        "regular_wages": "1", "vacation_pay": "0", "external_reference": "W2"}, headers=w.headers(w.owner_a))
    assert over.status_code == 400 and "overlap" in over.get_json()["error"]
    after = w.client.post("/compliance/holiday-earnings", json={
        "location_id": w.loc_a, "user_id": w.staff_a, "start_date": "2026-12-28", "end_date": "2027-01-03",
        "regular_wages": "1", "vacation_pay": "0", "external_reference": "W3"}, headers=w.headers(w.owner_a))
    assert after.status_code == 400 and "counted twice" in after.get_json()["error"]
    missing = w.client.post("/compliance/holiday-earnings", json={
        "location_id": w.loc_a, "user_id": w.staff_a, "start_date": "2026-12-07", "end_date": "2026-12-13",
        "regular_wages": "1", "external_reference": "W4"}, headers=w.headers(w.owner_a))
    assert missing.status_code == 400 and "vacation_pay is required" in missing.get_json()["error"]
    mgr = w.client.post("/compliance/holiday-earnings", json={
        "location_id": w.loc_a, "user_id": w.staff_a, "start_date": "2026-12-07", "end_date": "2026-12-13",
        "regular_wages": "1", "vacation_pay": "0", "external_reference": "W5"}, headers=w.headers(w.manager_a))
    assert mgr.status_code == 403
    # a record straddling the window can't be counted exactly
    record(app, w, date(2026, 12, 7), date(2026, 12, 27), "2400.00", "96.00", ref="W6")
    e = decide(w, ent(app, w, NYD), **DAY_OFF)
    assert e["holiday_component"]["holiday_pay"] == "166.40"                           # 800+2400, 32+96
    e2 = decide(w, ent(app, w, XMAS), **DAY_OFF)                                        # window Nov 23 - Dec 20
    assert e2["status"] == "needs_review" and any("crosses the lookback window" in a for a in e2["actions"])


def test_vacation_pay_method_unknown_or_when_taken_needs_records(app, hw):
    w = hw
    history_from(app, w, date(2026, 11, 1))
    for dd in range(5):
        d = date(2026, 12, 7) + timedelta(days=dd)
        entry(app, w.staff_a, t(d, 9), t(d, 17), shift_loc=w.loc_a, w=w)
    ent_id = ent(app, w, NYD)
    e = decide(w, ent_id, **DAY_OFF)
    assert any("vacation pay is paid isn't recorded" in a for a in e["actions"])     # unknown: no 4% assumed
    with app.app_context():
        Employment.query.filter_by(user_id=w.staff_a).first().vacation_pay_method = "when_taken"
        db.session.commit()
    e = get_ent(w, ent_id)
    assert any("when vacation is taken" in a for a in e["actions"])
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), None, "0.00", ref="No vacation taken", kind="vacation_pay")
    e = get_ent(w, ent_id)
    assert e["holiday_component"]["holiday_pay"] == "40.00" and e["status"] == "preview"   # $800 / 20, live


# ── Workflow, security, concurrency, exports ─────────────────────────────────────────────────

def test_permissions_on_direct_api_requests(app, hw):
    w = hw
    ent_id = ent(app, w, NYD)
    with app.app_context():
        role_sup = w._role(w.loc_a, "Supervisor")
        sup = w._user("sup@a.test", "Sue Sup", w.comp_a, w.loc_a, role_sup, rate=22)
        db.session.commit()
    c = w.client
    assert c.get(f"/compliance/holidays/{ent_id}", headers=w.headers(w.staff_a2)).status_code == 403
    assert c.get(f"/compliance/holidays?location_id={w.loc_a}", headers=w.headers(w.staff_a)).status_code == 403
    assert c.get(f"/compliance/holidays/{ent_id}", headers=w.headers(w.owner_b)).status_code == 403
    assert c.put(f"/compliance/holidays/{ent_id}/decision", json=DAY_OFF, headers=w.headers(w.owner_b)).status_code == 403
    assert c.get(f"/compliance/holidays/{ent_id}", headers=w.headers(sup)).status_code == 200
    assert c.put(f"/compliance/holidays/{ent_id}/decision", json=DAY_OFF, headers=w.headers(sup)).status_code == 403
    assert c.put(f"/compliance/holidays/{ent_id}/external", json={"amount": "1", "reference": "x"},
                 headers=w.headers(sup)).status_code == 403
    assert c.get(f"/compliance/holiday-earnings?location_id={w.loc_b}&user_id={w.staff_a}",
                 headers=w.headers(w.owner_b)).status_code == 404
    assert c.post("/compliance/holiday-earnings", json={"location_id": w.loc_b, "user_id": w.staff_a, "start_date": "2026-11-30",
                                                        "end_date": "2026-12-06", "regular_wages": "1", "vacation_pay": "0",
                                                        "external_reference": "x"}, headers=w.headers(w.owner_b)).status_code == 404


def test_concurrent_retries_dont_duplicate(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    with app.app_context():
        svc = HolidayService()
        ids = {svc.ensure(w.comp_a, w.staff_a, NYD).ent_id for _ in range(3)}
        assert len(ids) == 1
    ent_id = ids.pop()
    decide(w, ent_id, **DAY_OFF)
    pid, _ = sheet(w, NYD)
    approve(w, pid)
    assert approve(w, pid, expect=400)["error"] == "Already approved"
    with app.app_context():
        assert TimesheetApproval.query.filter_by(period_id=pid, user_id=w.staff_a).count() == 1
        assert HolidayEntitlement.query.get(ent_id).holiday_period_id == pid
    assert w.client.put(f"/compliance/holidays/{ent_id}/decision", json={"qualification": "failed", "note": "x"},
                        headers=w.headers(w.manager_a)).status_code == 400          # frozen: unapprove first


def test_closed_period_export_unchanged_and_reconciles(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    _forty_then_nyd(app, w)
    decide(w, ent(app, w, NYD), ordinary_working_day=True, on_vacation=False, work_arrangement="required",
           compensation="premium", qualification="met", note=MET)
    pid, ts = sheet(w, NYD)
    approve(w, pid)
    # Ria has no shift but is covered on Jan 1: an undecided holiday blocks closing (audit defect:
    # close() used to check only people with punches, so her holiday pay could miss the export).
    r = w.client.post(f"/compliance/pay-periods/{pid}/close", headers=w.headers(w.owner_a))
    assert r.status_code == 400 and "Ria Barista" in r.get_json()["error"]
    for other in (w.staff_a2, w.manager_a):                 # non-working days for them: substitute later
        decide(w, ent(app, w, NYD, other), **NON_WORKING)
    decide(w, ent(app, w, NYD, w.owner_a), **OWNER_NOT_EMPLOYEE)
    r = w.client.post(f"/compliance/pay-periods/{pid}/close", headers=w.headers(w.owner_a))
    assert r.status_code == 200, r.get_json()
    csv1 = w.client.get(f"/compliance/pay-periods/{pid}/export.csv", headers=w.headers(w.owner_a)).get_data(as_text=True)
    header, row = csv1.splitlines()[0].split(","), None
    import csv as _csv
    import io
    rows = list(_csv.DictReader(io.StringIO(csv1)))
    sam = next(r for r in rows if r["employee_id"] == str(w.staff_a))
    assert (sam["regular_pay"], sam["premium_pay"], sam["holiday_pay"], sam["total_pay"]) == \
        ("800.00", "240.00", "166.40", "1206.40")
    assert Decimal(sam["regular_pay"]) + Decimal(sam["overtime_pay"]) + Decimal(sam["premium_pay"]) + \
        Decimal(sam["holiday_pay"]) == Decimal(sam["total_pay"])                        # premium base counted once
    assert "New Year's Day 2027-01-01: S28_PREMIUM; 2026-11-30..2026-12-27" in sam["holiday_detail"]
    import os
    if os.environ.get("M7_EVIDENCE_DIR"):          # report evidence only; synthetic data
        import json
        d = os.environ["M7_EVIDENCE_DIR"]
        open(os.path.join(d, "h05_export.csv"), "w").write(csv1)
        item = next(i for i in ts["holidays"] if i["pays_here"])
        view = {k: ts[k] for k in ("name", "worked_hours", "regular_hours", "overtime_hours", "premium_hours", "regular_pay",
                                   "overtime_pay", "premium_pay", "holiday_pay", "total_pay")}
        view["holiday"] = {k: item[k] for k in ("holiday_name", "holiday_date", "status")}
        view["holiday"]["decision"] = {k: item["decision"][k] for k in ("path", "label", "legal_basis")}
        view["holiday"]["lookback"] = {k: item["holiday_component"]["lookback"][k]
                                       for k in ("window_start", "window_end", "regular_wages", "vacation_pay", "formula", "status")}
        view["holiday"]["hours_on_holiday"] = item["evidence"]["worked_minutes_on_holiday"] / 60
        open(os.path.join(d, "h05_manager_view.json"), "w").write(json.dumps(view, indent=2))
        from models import TimesheetApproval                    # the approved snapshot the export came from
        with app.app_context():
            ap = TimesheetApproval.query.filter_by(period_id=pid, user_id=w.staff_a).one()
            snap = {k: ap.snapshot.get(k) for k in ("worked_hours", "regular_hours", "overtime_hours", "premium_hours",
                                                    "regular_pay", "overtime_pay", "premium_pay", "holiday_pay",
                                                    "total_pay")}
            snap["approved_at"] = ap.approved_at.isoformat()
        open(os.path.join(d, "h05_approved_snapshot.json"), "w").write(json.dumps(snap, indent=2))
    # later changes (rate, a new record) don't touch the closed export
    with app.app_context():
        Employment.query.filter_by(user_id=w.staff_a).first().hourly_rate = Decimal("99")
        db.session.commit()
    csv2 = w.client.get(f"/compliance/pay-periods/{pid}/export.csv", headers=w.headers(w.owner_a)).get_data(as_text=True)
    assert csv2 == csv1


def test_non_ontario_store_gets_no_holiday_items(app, hw):
    w = hw
    with app.app_context():
        LaborPolicy.query.get(w.loc_a).jurisdiction = "XX-TEST"
        db.session.commit()
    entry(app, w.staff_a, t(NYD, 9), t(NYD, 17), shift_loc=w.loc_a, w=w)
    with app.app_context():
        svc = HolidayService()
        assert svc.ensure_period(PayPeriodService().period_for(w.loc_a, NYD)) == []
        assert svc.premium_entry_ids(w.staff_a, w.comp_a, __import__("services.compliance_service", fromlist=["x"])
                                     .ComplianceService.work_facts(w.staff_a, w.comp_a, t(NYD, 0), t(NYD, 23), False)) == set()


def test_mobile_contract_keys_preserved(app, hw):
    w = hw
    entry(app, w.staff_a, t(date(2026, 12, 21), 9), t(date(2026, 12, 21), 17), shift_loc=w.loc_a, w=w)
    r = w.client.get("/compliance/my-timesheet?date=2026-12-21", headers=w.headers(w.staff_a))
    assert r.status_code == 200
    ts = r.get_json()["timesheet"]
    for k in ("worked_hours", "regular_hours", "overtime_hours", "payable_hours", "entries", "missing_punches",
              "approved", "hourly_rate", "scheduled_hours"):
        assert k in ts
    for k in ("date", "clock_in", "clock_out", "worked_hours", "overtime_hours"):
        assert k in ts["entries"][0]


def test_statement_printable_but_not_proof_of_delivery(app, hw):
    w = hw
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **NON_WORKING)
    assert w.client.get(f"/compliance/holidays/{ent_id}/statement", headers=w.headers(w.manager_a)).status_code == 400
    w.client.put(f"/compliance/holidays/{ent_id}/substitute", json={"substitute_date": "2027-01-15"},
                 headers=w.headers(w.manager_a))
    r = w.client.get(f"/compliance/holidays/{ent_id}/statement", headers=w.headers(w.manager_a))
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Friday January 15, 2027" in html and "New Year's Day" in html
    e = get_ent(w, ent_id)
    assert e["substitute_component"]["statement_given_on"] is None                     # printing records nothing
    assert any("printing doesn't prove delivery" in f for f in e["flags"])
