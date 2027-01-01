"""M7.1: regression tests for the independent review of M7 (findings R1-R8, Dec 28, 2026).

Each test states the behaviour the review (or Ontario's guidance) requires. They were written and
run against the M7 tip 7443d0ec before any fix; the report lists which failed there and why.
Every expected number is worked out by hand in the comment next to it. Synthetic data only.
"""
import csv
import io
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from extensions import db
from models import (Employment, HolidayEntitlement, LaborPolicy, PayPeriod, TimeEntry, TimeOffRequest,
                    TimesheetApproval)
from rules import holidays as H
from services.holiday_service import HolidayService, entry_pay
from services.pay_period_service import PayPeriodService
from utils import timezones as tzu
from tests.test_public_holidays import (BOXING, NYD, NOW, UTC, XMAS, approve, decide, ent, entry, get_ent,  # noqa: F401
                                        history_from, hw, record, sheet, t)

MET_NOTE = "Worked the last and first scheduled days (payroll records)"
DAY_OFF = dict(ordinary_working_day=True, on_vacation=False, work_arrangement="none", qualification="met", note=MET_NOTE)
NON_WORKING = dict(ordinary_working_day=False, on_vacation=False, work_arrangement="none", qualification="met",
                   note=MET_NOTE)


def put(w, path, body, who=None):
    return w.client.put(path, json=body, headers=w.headers(who or w.manager_a))


def close(w, pid, expect=200):
    r = w.client.post(f"/compliance/pay-periods/{pid}/close", headers=w.headers(w.owner_a))
    assert r.status_code == expect, r.get_json()
    return r.get_json()


def export(w, pid):
    r = w.client.get(f"/compliance/pay-periods/{pid}/export.csv", headers=w.headers(w.owner_a))
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_data(as_text=True)


def csv_row(text, user_id):
    return next(r for r in csv.DictReader(io.StringIO(text)) if r["employee_id"] == str(user_id))


def dump_evidence(app, w, name, pid, user_id, csv_text=None, who=None):
    """Report evidence only (env M7_EVIDENCE_DIR): the manager view, the approved snapshot and the
    CSV row for one employee, with names, emails and references redacted. Synthetic data."""
    import json
    import os
    import re
    d = os.environ.get("M7_EVIDENCE_DIR")
    if not d:
        return
    ts = w.client.get(f"/compliance/pay-periods/{pid}/timesheets/{user_id}", headers=w.headers(who or w.owner_a)).get_json()
    keys = ("worked_hours", "regular_hours", "overtime_hours", "premium_hours", "regular_pay", "overtime_pay",
            "premium_pay", "holiday_pay", "total_pay", "approved", "can_approve", "changed_since_approval")
    view = {"period": f"{ts['period']['start_date']}..{ts['period']['end_date']}",
            **{k: ts["timesheet"].get(k) for k in keys},
            "holidays": [{"holiday": f"{i['holiday_name']} {i['holiday_date']}", "status": i["status"],
                          "path": i["decision"]["path"], "legal_basis": i["decision"]["legal_basis"],
                          "payable": [{k: p.get(k) for k in ("part", "pay_date", "holiday_pay", "window_start",
                                                             "window_end", "formula", "status")} for p in i["payable"]]}
                         for i in ts["timesheet"]["holidays"]]}
    with app.app_context():
        a = TimesheetApproval.query.filter_by(period_id=pid, user_id=user_id).first()
        snap = ({k: a.snapshot.get(k) for k in keys if k in a.snapshot} | {"approved_at": a.approved_at.isoformat()}) if a else None
    out = {"manager_view": view, "approved_snapshot": snap}
    red = lambda x: re.sub(r"PROV-\d+|PAY-REF-\w+|Form #\d+", "[ref]", re.sub(r"[\w.]+@a\.test", "[redacted]", x))  # noqa: E731
    open(os.path.join(d, f"{name}.json"), "w").write(red(json.dumps(out, indent=2).replace("Sam Staff", "Employee A")))
    if csv_text:
        open(os.path.join(d, f"{name}.csv"), "w").write(red(csv_text.replace("Sam Staff", "Employee A")
                                                                .replace("Ria Barista", "Employee B")
                                                                .replace("Max Manager", "Employee C")))


def others_decided(app, w, hd, facts=NON_WORKING):
    for other in (w.staff_a2, w.manager_a):
        decide(w, ent(app, w, hd, other), **facts)
    # M7.1 follow-up (R12): the owner is covered too; being an employee is recorded, never assumed.
    decide(w, ent(app, w, hd, w.owner_a), is_employee=False, note="Owner-director, not employed (synthetic)")


def vacation_each_pay(app, w, pct="4", user=None):
    with app.app_context():
        for e in Employment.query.filter_by(user_id=user or w.staff_a).all():
            e.vacation_pay_method, e.vacation_pay_percent = "each_pay", Decimal(pct)
        db.session.commit()


def shift_only(app, w, d, h1=9, h2=17, user=None, loc=None):
    with app.app_context():
        return w.shift(loc or w.loc_a, t(d, h1), hours=h2 - h1, assign=[user or w.staff_a], status="published")


def punch(app, user_id, sid, start, end, **kw):
    with app.app_context():
        e = TimeEntry(user_id=user_id, shift_id=sid, clock_in=start, clock_out=end,
                      total_minutes=int((end - start).total_seconds() // 60), **kw)
        db.session.add(e)
        db.session.commit()
        return e.entry_id


def set_policy(w, loc, owner, **body):
    r = w.client.put("/compliance/policy", json={"location_id": loc, **body}, headers=w.headers(owner))
    assert r.status_code == 200, r.get_json()


def second_store_job(app, w, user=None, loc=None):
    with app.app_context():
        role = w._role(loc or w.loc_a2, "Barista")
        db.session.add(Employment(user_id=user or w.staff_a, comp_id=w.comp_a, location_id=loc or w.loc_a2,
                                  role_id=role, status="active", hourly_rate=20, start_date=date(2026, 1, 1)))
        db.session.commit()


def payroll_store(w, pay_loc, effective_from, user=None, expect=200):
    r = w.client.post("/compliance/payroll-stores", json={
        "location_id": w.loc_a, "user_id": user or w.staff_a, "pay_location_id": pay_loc,
        "effective_from": effective_from, "note": "Confirmed with employee"}, headers=w.headers(w.owner_a))
    assert r.status_code == expect, r.get_json()
    return r.get_json()


# ═════════════════════════════════════════════════════════════════════════════════════════════
# R1. A provider amount must be paid, once, through approval, close, export and reopen.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_r1_provider_amount_no_shift_paid_once_through_close_export_reopen(app, hw):
    w = hw
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **DAY_OFF, room_and_board=True)
    r = put(w, f"/compliance/holidays/{ent_id}/external", {"amount": "171.25", "reference": "PROV-171"})
    assert r.status_code == 200 and r.get_json()["status"] == "resolved_external", r.get_json()
    pid, ts = sheet(w, NYD)
    assert (ts["holiday_pay"], ts["total_pay"], ts["holiday_blockers"]) == ("171.25", "171.25", [])
    approve(w, pid)
    others_decided(app, w, NYD)
    close(w, pid)
    csv1 = export(w, pid)
    sam = csv_row(csv1, w.staff_a)
    assert (sam["holiday_pay"], sam["total_pay"]) == ("171.25", "171.25")
    assert csv1.count("PROV-171") == 1                                       # one payment, one reference
    assert export(w, pid) == csv1                                            # repeat export identical
    r = w.client.post(f"/compliance/pay-periods/{pid}/reopen", json={"reason": "check provider amount"},
                      headers=w.headers(w.owner_a))
    assert r.status_code == 200, r.get_json()
    close(w, pid)
    assert export(w, pid) == csv1
    dump_evidence(app, w, "r1_provider_weekly", pid, w.staff_a, csv1)
    with app.app_context():
        assert TimesheetApproval.query.filter_by(user_id=w.staff_a).count() == 1
        assert HolidayEntitlement.query.get(ent_id).holiday_period_id == pid


def test_r1_provider_amount_with_worked_hours_needs_their_treatment(app, hw):
    w = hw
    sid = shift_only(app, w, NYD)
    punch(app, w.staff_a, sid, t(NYD, 9), t(NYD, 17))
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, room_and_board=True)
    e = put(w, f"/compliance/holidays/{ent_id}/external", {"amount": "171.25", "reference": "PROV-1"}).get_json()
    assert e["status"] == "needs_review" and any("hours worked on the holiday" in a for a in e["actions"])
    e = put(w, f"/compliance/holidays/{ent_id}/external",
            {"amount": "171.25", "reference": "PROV-1", "hours_treatment": "premium"}).get_json()
    assert e["status"] == "resolved_external", e
    _, ts = sheet(w, NYD)
    # 8 h x $20 x 1.5 = $240.00 premium; + $171.25 provider holiday pay = $411.25
    assert (ts["premium_pay"], ts["regular_pay"], ts["holiday_pay"], ts["total_pay"]) == \
        ("240.00", "0.00", "171.25", "411.25")


def test_r1_provider_amount_on_a_substitute_pay_date_and_verified_zero(app, hw):
    w = hw
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, room_and_board=True)
    e = put(w, f"/compliance/holidays/{ent_id}/external",
            {"amount": "171.25", "reference": "PROV-2", "pay_date": "2027-02-12"}).get_json()
    assert e["status"] == "resolved_external"
    _, jan = sheet(w, NYD)
    _, feb = sheet(w, date(2027, 2, 12))
    assert (jan["holiday_pay"], feb["holiday_pay"]) == ("0.00", "171.25")
    e = put(w, f"/compliance/holidays/{ent_id}/external", {"amount": "0", "reference": "PROV-3"}).get_json()
    _, jan = sheet(w, NYD)
    part = next(p for i in jan["holidays"] for p in i["payable"])
    assert (part["holiday_pay"], jan["holiday_blockers"]) == ("0.00", [])     # a verified zero, listed
    assert put(w, f"/compliance/holidays/{ent_id}/external", {"amount": "5"}).status_code == 400   # reference needed


# ═════════════════════════════════════════════════════════════════════════════════════════════
# R2. Qualification: s. 29(4), approved time off (Lev), partial shifts, contradictions.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_r2_section_29_paths_need_the_last_and_first_rule():
    none = {"last_first": "none"}
    base = dict(ordinary_working_day=False, on_vacation=False, work_arrangement="none")
    assert H.decide(NYD, base, none).status == "needs_review"                                      # unknown: pending
    for extra in ({}, {"pay_instead_agreement_date": date(2026, 12, 20)},
                  {"ordinary_working_day": True, "on_vacation": True}):
        d = H.decide(NYD, {**base, **extra, "qualification": "failed"}, none)
        assert (d.status, d.path) == ("not_owed", "NOT_QUALIFIED_S29"), extra
        assert "29(4)" in d.legal_basis
    leave = {"leave_or_layoff": True}
    assert H.decide(NYD, leave, none).status == "needs_review"
    assert H.decide(NYD, {**leave, "qualification": "failed"}, none).status == "not_owed"
    assert H.decide(NYD, {**leave, "qualification": "met"}, none).path == "S29_LEAVE_LAYOFF"
    ok = H.decide(NYD, {**base, "qualification": "reasonable_cause"}, none)
    assert (ok.status, ok.path) == ("ready", "S29_SUBSTITUTE")                 # earned at the holiday, once


def _lev(app, w, work_wednesday):
    """Mon Dec 28 - Thu Dec 31 and Mon Jan 4 scheduled; the employer approved Thursday off."""
    for d in (date(2026, 12, 28), date(2026, 12, 29)):
        punch(app, w.staff_a, shift_only(app, w, d), t(d, 9), t(d, 17))
    wed = shift_only(app, w, date(2026, 12, 30))
    if work_wednesday:
        punch(app, w.staff_a, wed, t(date(2026, 12, 30), 9), t(date(2026, 12, 30), 17))
    shift_only(app, w, date(2026, 12, 31))
    with app.app_context():
        db.session.add(TimeOffRequest(user_id=w.staff_a, comp_id=w.comp_a, start_date=date(2026, 12, 31),
                                      end_date=date(2026, 12, 31), request_type="vacation", status="approved"))
        db.session.commit()
    jan4 = date(2027, 1, 4)
    punch(app, w.staff_a, shift_only(app, w, jan4), t(jan4, 9), t(jan4, 17))
    return decide(w, ent(app, w, NYD), ordinary_working_day=True, on_vacation=False, work_arrangement="none")


def test_r2_approved_day_off_moves_the_last_day_to_the_previous_scheduled_day(app, hw):
    w = hw
    e = _lev(app, w, work_wednesday=False)
    detail = e["evidence"]["last_first_detail"]
    assert detail["last_before"] == "2026-12-30"                     # Lev: Wednesday, not the approved Thursday
    assert e["evidence"]["last_first"] == "unclear" and e["status"] == "needs_review"


def test_r2_approved_day_off_then_previous_day_worked_qualifies(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    e = _lev(app, w, work_wednesday=True)
    assert e["evidence"]["last_first"] == "met" and e["evidence"]["last_first_detail"]["last_before"] == "2026-12-30"
    assert e["holiday_component"]["holiday_pay"] == "166.40"


@pytest.mark.parametrize("gap", [0, 1, 14, 15, 16])
def test_r2_adjacent_day_shortfalls_go_to_review_never_auto_met(app, hw, gap):
    w = hw
    dec31, jan2 = date(2026, 12, 31), date(2027, 1, 2)
    punch(app, w.staff_a, shift_only(app, w, dec31), t(dec31, 9), t(dec31, 17) - timedelta(minutes=gap))
    punch(app, w.staff_a, shift_only(app, w, jan2), t(jan2, 9), t(jan2, 17))
    e = decide(w, ent(app, w, NYD), ordinary_working_day=True, on_vacation=False, work_arrangement="none")
    if gap == 0:
        assert e["evidence"]["last_first"] == "met"
    else:
        assert e["evidence"]["last_first"] == "unclear" and e["decision"]["status"] == "needs_review"
        assert e["decision"]["path"] is None                                 # flagged, never denied


def test_r2_holiday_shift_465_of_480_minutes_is_not_auto_completed(app, hw):
    w = hw
    sid = shift_only(app, w, NYD)
    punch(app, w.staff_a, sid, t(NYD, 9), t(NYD, 16, 45))
    e = decide(w, ent(app, w, NYD), ordinary_working_day=True, on_vacation=False, work_arrangement="required",
               compensation="premium", qualification="met", note=MET_NOTE)
    assert e["status"] == "needs_review" and any("not fully worked" in a for a in e["actions"])


def test_r2_contradictions_and_strict_values_are_refused(app, hw, monkeypatch):
    w = hw
    ent_id = ent(app, w, NYD)
    assert put(w, f"/compliance/holidays/{ent_id}/decision", {"ordinary_working_day": "no"}).status_code == 400
    assert put(w, f"/compliance/holidays/{ent_id}/decision", {"on_vacation": 1}).status_code == 400
    # "met" against evidence that isn't met is an exceptional decision: it needs a reason
    assert put(w, f"/compliance/holidays/{ent_id}/decision", {"qualification": "met"}).status_code == 400
    assert put(w, f"/compliance/holidays/{ent_id}/decision", {"qualification": "met", "note": MET_NOTE}).status_code == 200
    monkeypatch.setattr(tzu, "utc_now", lambda: datetime(2026, 12, 28, 17, tzinfo=UTC))
    shift_only(app, w, NYD)
    dec23 = date(2026, 12, 23)
    punch(app, w.staff_a, shift_only(app, w, dec23), t(dec23, 9), t(dec23, 17))     # last before: worked
    shift_only(app, w, date(2027, 1, 4))                                            # first after: still ahead
    r = put(w, f"/compliance/holidays/{ent_id}/decision", {"work_arrangement": "required", "compensation": "premium",
                                                           "holiday_work": "completed", "note": "x"})
    assert r.status_code == 400 and "hasn't happened" in r.get_json()["error"]          # future shift "completed"
    r = put(w, f"/compliance/holidays/{ent_id}/decision", {"qualification": "met", "note": "x"})
    assert r.status_code == 400                                                         # first-after day is in the future


# ═════════════════════════════════════════════════════════════════════════════════════════════
# R3. Substitute statements before attendance is known; delivery evidence kept separately.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_r3_statement_can_be_issued_before_attendance_is_known(app, hw, monkeypatch):
    w = hw
    now = [datetime(2026, 12, 28, 17, tzinfo=UTC)]
    monkeypatch.setattr(tzu, "utc_now", lambda: now[0])
    shift_only(app, w, NYD)
    ent_id = ent(app, w, NYD)
    e = decide(w, ent_id, ordinary_working_day=True, on_vacation=False, work_arrangement="required",
               compensation="substitute")
    assert e["status"] == "needs_review"                                         # attendance still unknown
    sub = e["substitute_component"]
    assert sub is not None and sub["planned"] is True                            # but the terms can be prepared
    path = f"/compliance/holidays/{ent_id}/substitute"
    assert put(w, path, {"substitute_date": "2027-02-12", "statement_given_on": "2026-12-28"}).status_code == 200
    html = w.client.get(f"/compliance/holidays/{ent_id}/statement", headers=w.headers(w.manager_a)).get_data(as_text=True)
    assert "Friday February 12, 2027" in html
    assert put(w, path, {"statement_given_on": "2026-12-29"}).status_code == 400   # no future delivery attestations
    e = put(w, path, {"substitute_date": "2027-02-19"}).get_json()
    assert e["substitute_component"]["statement_given_on"] is None                # changed date: reconfirm delivery
    prior = [s for s in e["substitute_component"]["statements"] if s["substitute_date"] == "2027-02-12"]
    assert prior and prior[0]["given_on"] == "2026-12-28"                         # the earlier statement is kept
    now[0] = datetime(2026, 12, 30, 17, tzinfo=UTC)
    e = put(w, path, {"statement_given_on": "2026-12-30"}).get_json()
    assert not any("not before the holiday" in f for f in e["flags"])
    now[0] = datetime(2027, 1, 5, 17, tzinfo=UTC)
    put(w, path, {"substitute_date": "2027-02-26"})
    e = put(w, path, {"statement_given_on": "2027-01-05"}).get_json()
    assert any("not before the holiday" in f for f in e["flags"])                 # late notice stays visible
    e = put(w, path, {"substitute_date": None}).get_json()                        # cancelled
    assert e["substitute_component"]["statement_given_on"] is None
    assert e["substitute_component"]["status_label"] == "to schedule"


def test_r3_work_on_the_substitute_day_and_a_passed_date(app, hw):
    w = hw
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **NON_WORKING)
    put(w, f"/compliance/holidays/{ent_id}/substitute", {"substitute_date": "2027-02-12", "statement_given_on": "2026-12-20"})
    e = get_ent(w, ent_id)
    assert e["substitute_component"]["status_label"] != "taken"                   # a past date alone proves nothing
    feb12 = date(2027, 2, 12)
    punch(app, w.staff_a, shift_only(app, w, feb12), t(feb12, 9), t(feb12, 17))
    e = get_ent(w, ent_id)
    assert any("worked on the substitute day" in a for a in e["actions"])


def test_r3_later_substitute_doesnt_block_the_original_payroll(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    sid = shift_only(app, w, NYD)
    punch(app, w.staff_a, sid, t(NYD, 9), t(NYD, 17))
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, ordinary_working_day=True, on_vacation=False, work_arrangement="agreed",
           work_agreement_date="2026-12-10", work_agreement_ref="Form #9", qualification="met", note=MET_NOTE)
    put(w, f"/compliance/holidays/{ent_id}/substitute", {"substitute_date": "2027-02-12", "statement_given_on": "2026-12-20"})
    jan12 = date(2027, 1, 12)
    punch(app, w.staff_a, shift_only(app, w, jan12), t(jan12, 9), t(jan12, 17))   # in the Feb 12 window, unapproved
    pid, ts = sheet(w, NYD)
    assert ts["holiday_blockers"] == [] and ts["regular_pay"] == "160.00"
    approve(w, pid)
    _, feb = sheet(w, date(2027, 2, 12))
    assert feb["holiday_blockers"]                                                 # the substitute is reviewed where it's paid


# ═════════════════════════════════════════════════════════════════════════════════════════════
# R4. Biweekly payroll: the view and the approval agree.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def _mon_thu(app, w, first_monday, weeks):
    for k in range(weeks):
        for dd in range(4):
            d = first_monday + timedelta(weeks=k, days=dd)
            entry(app, w.staff_a, t(d, 8), t(d, 18), shift_loc=w.loc_a, w=w)       # 10 h x $20 = $200 a day


def test_r4_biweekly_dec14_27_view_and_approval_agree(app, hw):
    w = hw
    set_policy(w, w.loc_a, w.owner_a, pay_frequency="biweekly", pay_period_anchor="2026-11-30")
    history_from(app, w, date(2026, 11, 1))
    vacation_each_pay(app, w)
    _mon_thu(app, w, date(2026, 11, 23), 4)                                        # Nov 23 - Dec 17
    for d in (date(2026, 11, 16), date(2026, 11, 30)):
        pid, _ = sheet(w, d)
        approve(w, pid)
    for hd in (XMAS, BOXING):
        decide(w, ent(app, w, hd), **DAY_OFF)
    pid, ts = sheet(w, XMAS)
    # Each: window Nov 23 - Dec 20, $3,200 + 4% = $128 -> $166.40; two = $332.80; Dec 14-17 = $800
    assert ts["holiday_blockers"] == [] and ts["can_approve"] is True, ts["holiday_blockers"]
    assert (ts["holiday_pay"], ts["regular_pay"], ts["total_pay"]) == ("332.80", "800.00", "1132.80")
    snap = approve(w, pid)
    assert snap["holiday_pay"] == "332.80"
    for hd in (XMAS, BOXING):
        others_decided(app, w, hd)
    close(w, pid)
    text = export(w, pid)
    sam = csv_row(text, w.staff_a)
    assert (sam["holiday_pay"], sam["total_pay"]) == ("332.80", "1132.80")
    dump_evidence(app, w, "r4_biweekly_dec14_27", pid, w.staff_a, text)


def test_r4_biweekly_dec21_jan3_holiday_pay_in_the_same_approval(app, hw):
    w = hw
    set_policy(w, w.loc_a, w.owner_a, pay_frequency="biweekly", pay_period_anchor="2026-11-09")
    history_from(app, w, date(2026, 11, 1))
    vacation_each_pay(app, w)
    _mon_thu(app, w, date(2026, 11, 23), 6)                                        # Nov 23 - Dec 31
    for d in (date(2026, 11, 23), date(2026, 12, 7)):
        pid, _ = sheet(w, d)
        approve(w, pid)
    for hd in (XMAS, BOXING, NYD):
        decide(w, ent(app, w, hd), **DAY_OFF)
    pid, ts = sheet(w, XMAS)
    # Dec 25, 26: $166.40 each (window Nov 23 - Dec 20).
    # Jan 1: window Nov 30 - Dec 27 = $3,200; vacation 4% x ($3,200 + $166.40 + $166.40) = $141.31;
    #        ($3,200 + $141.31) / 20 = $167.0655 -> $167.07.  Holiday pay $499.87; Dec 21-24 + 28-31 = $1,600.
    assert ts["holiday_blockers"] == [] and ts["can_approve"] is True, ts["holiday_blockers"]
    amounts = sorted(p["holiday_pay"] for i in ts["holidays"] for p in i["payable"])
    assert amounts == ["166.40", "166.40", "167.07"]
    assert (ts["holiday_pay"], ts["regular_pay"], ts["total_pay"]) == ("499.87", "1600.00", "2099.87")
    approve(w, pid)
    for hd in (XMAS, BOXING, NYD):
        others_decided(app, w, hd)
    close(w, pid)
    text = export(w, pid)
    sam = csv_row(text, w.staff_a)
    assert (sam["holiday_pay"], sam["total_pay"]) == ("499.87", "2099.87")
    dump_evidence(app, w, "r4_biweekly_dec21_jan3", pid, w.staff_a, text)


def test_r4_genuinely_unapproved_earlier_weeks_still_block(app, hw):
    w = hw
    set_policy(w, w.loc_a, w.owner_a, pay_frequency="biweekly", pay_period_anchor="2026-11-30")
    history_from(app, w, date(2026, 11, 1))
    vacation_each_pay(app, w)
    _mon_thu(app, w, date(2026, 11, 23), 4)
    decide(w, ent(app, w, XMAS), **DAY_OFF)
    pid, ts = sheet(w, XMAS)
    assert ts["can_approve"] is False and any("2026-11-23" in b or "not yet approved" in b for b in ts["holiday_blockers"])
    assert approve(w, pid, expect=400)


# ═════════════════════════════════════════════════════════════════════════════════════════════
# R5. Vacation pay: one source per day.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_r5_vacation_record_cannot_duplicate_an_earnings_record(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00", ref="E-1")
    r = w.client.post("/compliance/holiday-earnings", json={
        "location_id": w.loc_a, "user_id": w.staff_a, "kind": "vacation_pay", "start_date": "2026-11-30",
        "end_date": "2026-12-27", "vacation_pay": "128.00", "external_reference": "V-1"}, headers=w.headers(w.owner_a))
    assert r.status_code == 400 and "already" in r.get_json()["error"]
    e = decide(w, ent(app, w, NYD), **DAY_OFF)
    assert e["holiday_component"]["holiday_pay"] == "166.40"                       # not $172.80


def test_r5_percentage_only_on_days_without_a_vacation_record(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 14))
    vacation_each_pay(app, w)
    record(app, w, date(2026, 11, 30), date(2026, 12, 13), "1600.00", "64.00", ref="E-2")
    _mon_thu(app, w, date(2026, 12, 14), 2)                                         # Dec 14-17, 21-24: $1,600
    record(app, w, date(2026, 12, 14), date(2026, 12, 20), None, "32.00", ref="V-2", kind="vacation_pay")
    for hd in (XMAS, BOXING):
        decide(w, ent(app, w, hd), **NON_WORKING)
    ent_id = ent(app, w, NYD)
    e = decide(w, ent_id, **DAY_OFF)
    lb = e["holiday_component"]["lookback"]
    # regular $1,600 + $1,600; vacation $64 + $32 (record) + 4% x $800 (Dec 21-24 only) = $128 -> $166.40
    assert (lb["regular_wages"], lb["vacation_pay"], lb["amount"]) == ("3200.00", "128.00", "166.40")
    with app.app_context():
        rid = next(r.record_id for r in __import__("models").HolidayEarningsRecord.query.filter_by(external_reference="V-2"))
    assert w.client.post(f"/compliance/holiday-earnings/{rid}/void", json={"reason": "provider corrected"},
                         headers=w.headers(w.owner_a)).status_code == 200
    record(app, w, date(2026, 12, 14), date(2026, 12, 20), None, "30.00", ref="V-3", kind="vacation_pay")
    lb = get_ent(w, ent_id)["holiday_component"]["lookback"]
    assert (lb["vacation_pay"], lb["amount"]) == ("126.00", "166.30")               # (3200 + 126) / 20


def test_r5_no_obligation_is_created_for_a_holiday_before_hire(app, hw):
    w = hw
    history_from(app, w, date(2026, 11, 1))
    vacation_each_pay(app, w)
    with app.app_context():
        Employment.query.filter_by(user_id=w.staff_a).first().start_date = date(2026, 12, 27)   # hired after Dec 25/26
        db.session.commit()
    e = decide(w, ent(app, w, NYD), **DAY_OFF)
    lb = e["holiday_component"]["lookback"]
    # Nov 30 - Dec 26 before hire (27 verified-zero days); Dec 27 no work: ($0 + $0) / 20 = $0.00, final
    assert (lb["amount"], lb["status"], lb["verified_zero_days"]) == ("0.00", "final", 27), lb
    with app.app_context():
        assert HolidayEntitlement.query.filter_by(user_id=w.staff_a, holiday_date=XMAS).count() == 0


def test_r5_five_years_of_employment_needs_at_least_six_percent(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "192.00")
    vacation_each_pay(app, w, "4")
    with app.app_context():
        Employment.query.filter_by(user_id=w.staff_a).first().start_date = date(2020, 6, 1)
        db.session.commit()
    _mon_thu(app, w, date(2026, 12, 28), 1)                       # some ProShifts days after the history start
    ent_id = ent(app, w, date(2027, 2, 15))                       # Family Day: window Jan 11 - Feb 7
    _mon_thu(app, w, date(2027, 1, 11), 4)
    e = decide(w, ent_id, **DAY_OFF)
    assert any("6%" in a for a in e["actions"])
    vacation_each_pay(app, w, "6")
    e = get_ent(w, ent_id)
    assert not any("6%" in a for a in e["actions"])


# ═════════════════════════════════════════════════════════════════════════════════════════════
# R6. Historical wages and rounding.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def _approved_dec7_week(app, w):
    history_from(app, w, date(2026, 11, 1))
    vacation_each_pay(app, w)
    entry(app, w.staff_a, t(date(2026, 12, 7), 9), t(date(2026, 12, 7), 17), shift_loc=w.loc_a, w=w)   # 8 h x $20
    pid, _ = sheet(w, date(2026, 12, 7))
    approve(w, pid)
    for hd in (XMAS, BOXING):
        decide(w, ent(app, w, hd), **NON_WORKING)
    return pid


def test_r6_pre_m7_snapshot_is_not_repriced_at_todays_rate(app, hw):
    w = hw
    pid = _approved_dec7_week(app, w)
    with app.app_context():
        a = TimesheetApproval.query.filter_by(period_id=pid, user_id=w.staff_a).one()
        snap = dict(a.snapshot)
        snap["entries"] = [{k: v for k, v in r.items() if k not in ("regular_wages", "overtime_pay", "premium_pay")}
                           for r in snap["entries"]]                               # as approved before M7
        a.snapshot = snap
        Employment.query.filter_by(user_id=w.staff_a).first().hourly_rate = Decimal("25")
        db.session.commit()
    e = decide(w, ent(app, w, NYD), **DAY_OFF)
    # Old behaviour: 8 h x $25 = $200 + 4% = $208 -> $10.40 (today's rate). The approved $20 gives $8.32.
    assert e["holiday_component"]["holiday_pay"] in (None, "8.32")
    assert e["holiday_component"]["holiday_pay"] != "10.40"


def test_r6_null_regular_wages_in_a_snapshot_is_an_issue_not_a_crash(app, hw):
    w = hw
    pid = _approved_dec7_week(app, w)
    with app.app_context():
        a = TimesheetApproval.query.filter_by(period_id=pid, user_id=w.staff_a).one()
        snap = dict(a.snapshot)
        snap["entries"] = [{**r, "regular_wages": None} for r in snap["entries"]]
        a.snapshot = snap
        db.session.commit()
    r = put(w, f"/compliance/holidays/{ent(app, w, NYD)}/decision", DAY_OFF)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json()["status"] == "needs_review"


def test_r6_negative_rounding_never_offsets_premium_pay(app, hw):
    w = hw
    sid = shift_only(app, w, NYD)
    punch(app, w.staff_a, sid, t(NYD, 9), t(NYD, 17), payable_clock_out=t(NYD, 16, 55))
    decide(w, ent(app, w, NYD), ordinary_working_day=True, on_vacation=False, work_arrangement="required",
           compensation="premium", qualification="met", note=MET_NOTE, holiday_work="completed")
    _, ts = sheet(w, NYD)
    # Rounded back 5 min: no negative regular wages. Premium stays on the 480 actual minutes (R9,
    # follow-up review): 480 / 60 x $20 x 1.5 = $240.00 (M7.1 had accepted $237.50).
    assert (ts["regular_pay"], ts["premium_pay"]) == ("0.00", "240.00")
    assert all(Decimal(r["regular_wages"]) >= 0 for r in ts["entries"])


def test_r6_approved_snapshot_is_shown_apart_from_a_recalculation(app, hw):
    w = hw
    entry(app, w.staff_a, t(date(2026, 12, 7), 9), t(date(2026, 12, 7), 17), shift_loc=w.loc_a, w=w)
    pid, _ = sheet(w, date(2026, 12, 7))
    approve(w, pid)
    with app.app_context():
        Employment.query.filter_by(user_id=w.staff_a).first().hourly_rate = Decimal("25")
        db.session.commit()
    _, ts = sheet(w, date(2026, 12, 7))
    assert ts["approved_totals"]["total_pay"] == "160.00" and ts["total_pay"] == "200.00"
    assert ts["changed_since_approval"] is True


# ═════════════════════════════════════════════════════════════════════════════════════════════
# R7. Approved decisions are locked; corrections and close stay consistent.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_r7_regular_pay_holiday_decision_is_locked_by_approval(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    sid = shift_only(app, w, NYD)
    punch(app, w.staff_a, sid, t(NYD, 9), t(NYD, 17))
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, ordinary_working_day=True, on_vacation=False, work_arrangement="agreed",
           work_agreement_date="2026-12-10", work_agreement_ref="Form #9", qualification="met", note=MET_NOTE)
    pid, _ = sheet(w, NYD)
    approve(w, pid)
    r = put(w, f"/compliance/holidays/{ent_id}/decision", {"compensation": "premium", "premium_agreement_date": "2026-12-10",
                                                           "premium_agreement_ref": "Form #9"})
    assert r.status_code == 400 and "approved" in r.get_json()["error"]
    # tracked later settlement of the substitute is still allowed
    assert put(w, f"/compliance/holidays/{ent_id}/substitute", {"substitute_date": "2027-02-12"}).status_code == 200


def test_r7_premium_only_outcome_is_locked_by_approval(app, hw):
    w = hw
    sid = shift_only(app, w, NYD)
    punch(app, w.staff_a, sid, t(NYD, 9), t(NYD, 13))
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, ordinary_working_day=True, on_vacation=False, work_arrangement="required",
           compensation="premium", qualification="met", holiday_work="no_reasonable_cause", note="Left at 1 pm")
    pid, ts = sheet(w, NYD)
    assert ts["premium_pay"] == "120.00"
    approve(w, pid)
    assert put(w, f"/compliance/holidays/{ent_id}/decision", {"holiday_work": "reasonable_cause",
                                                              "note": "changed my mind"}).status_code == 400


def test_r7_correction_that_withdraws_an_approval_releases_the_holiday(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    dec29 = date(2026, 12, 29)
    eid = punch(app, w.staff_a, shift_only(app, w, dec29), t(dec29, 9), t(dec29, 17))
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **DAY_OFF)
    pid, _ = sheet(w, NYD)
    approve(w, pid)
    r = w.client.patch(f"/time-entries/{eid}", json={"clock_out": t(dec29, 16).isoformat(), "reason": "left early"},
                       headers=w.headers(w.owner_a))
    assert r.status_code == 200, r.get_json()
    with app.app_context():
        e = HolidayEntitlement.query.get(ent_id)
        assert TimesheetApproval.query.filter_by(period_id=pid, user_id=w.staff_a).count() == 0
        assert e.holiday_period_id is None and not (e.frozen or {}).get("holiday")


def test_r7_close_revalidates_holiday_amounts_against_the_approval(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00", ref="R-1")
    decide(w, ent(app, w, NYD), **DAY_OFF)
    pid, _ = sheet(w, NYD)
    approve(w, pid)
    others_decided(app, w, NYD)
    with app.app_context():
        rid = __import__("models").HolidayEarningsRecord.query.filter_by(external_reference="R-1").one().record_id
    w.client.post(f"/compliance/holiday-earnings/{rid}/void", json={"reason": "corrected"}, headers=w.headers(w.owner_a))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3300.00", "132.00", ref="R-2")
    r = close(w, pid, expect=400)
    assert "changed after approval" in r["error"]


# ═════════════════════════════════════════════════════════════════════════════════════════════
# R8. Coverage, primary payroll store, scope and visibility.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_r8_general_manager_with_no_shifts_is_evaluated(app, hw):
    w = hw
    with app.app_context():
        gm = w._user("gm@a.test", "Gail GM", w.comp_a, w.loc_a, w._role(w.loc_a, "General Manager"), rate=35)
        db.session.commit()
    r = w.client.get(f"/compliance/holidays?location_id={w.loc_a}&start=2027-01-01&end=2027-01-01",
                     headers=w.headers(w.owner_a))
    names = [i["user_id"] for h in r.get_json()["holidays"] for i in h["employees"]]
    assert gm in names


def test_r8_primary_payroll_store_is_explicit_and_effective_dated(app, hw):
    w = hw
    second_store_job(app, w)
    e = get_ent(w, ent(app, w, NYD))
    assert any("primary payroll store" in a for a in e["actions"])               # two stores, none confirmed
    payroll_store(w, w.loc_a, "2026-01-01")
    payroll_store(w, w.loc_a2, "2027-01-01")
    with app.app_context():
        mgr_up = w._user("up.mgr@a.test", "Uma Uptown", w.comp_a, w.loc_a2, w._role(w.loc_a2, "Manager"), rate=25)
        db.session.commit()
    x = get_ent(w, ent(app, w, XMAS))
    n = w.client.get(f"/compliance/holidays/{ent(app, w, NYD)}", headers=w.headers(mgr_up)).get_json()
    assert (x["pay_location_id"], n["pay_location_id"]) == (w.loc_a, w.loc_a2)
    assert not any("primary payroll store" in a for a in n["actions"])
    hist = w.client.get(f"/compliance/payroll-stores?location_id={w.loc_a}&user_id={w.staff_a}",
                        headers=w.headers(w.owner_a)).get_json()["assignments"]
    assert [(h["pay_location_id"], h["effective_from"], h["effective_to"]) for h in hist] == \
        [(w.loc_a, "2026-01-01", "2026-12-31"), (w.loc_a2, "2027-01-01", None)]
    assert w.client.post("/compliance/payroll-stores", json={"location_id": w.loc_a, "user_id": w.staff_a,
                                                             "pay_location_id": w.loc_a2, "effective_from": "2027-01-01"},
                         headers=w.headers(w.manager_a)).status_code == 403         # owners and GMs only


def test_r8_earnings_are_scoped_to_the_employees_pay_store(app, hw):
    w = hw
    with app.app_context():
        mgr_up = w._user("up.mgr@a.test", "Uma Uptown", w.comp_a, w.loc_a2, w._role(w.loc_a2, "Manager"), rate=25)
        db.session.commit()
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00", ref="SECRET-REF")
    r = w.client.get(f"/compliance/holiday-earnings?location_id={w.loc_a2}&user_id={w.staff_a}",
                     headers=w.headers(mgr_up))
    assert r.status_code in (403, 404) and "SECRET-REF" not in r.get_data(as_text=True)


def test_r8_holiday_list_has_the_ontario_guard(app, hw):
    w = hw
    with app.app_context():
        LaborPolicy.query.get(w.loc_a).jurisdiction = "XX-TEST"
        db.session.commit()
    r = w.client.get(f"/compliance/holidays?location_id={w.loc_a}&start=2027-01-01&end=2027-01-01",
                     headers=w.headers(w.owner_a))
    assert r.status_code == 200 and r.get_json()["holidays"] == []


def test_r8_staff_view_has_no_internal_review_details(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00", ref="PAYROLL-REF-9")
    decide(w, ent(app, w, NYD), **{**DAY_OFF, "note": "Doctor's note on file for Dec 31 (private)"})
    r = w.client.get("/compliance/my-timesheet?date=2027-01-01", headers=w.headers(w.staff_a))
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert "Doctor's note" not in body and "PAYROLL-REF-9" not in body
    items = r.get_json()["timesheet"]["holidays"]
    assert items and all(set(i) <= {"holiday_name", "holiday_date", "status", "payable", "label"} for i in items)
    assert items[0]["payable"][0]["holiday_pay"] == "166.40"


def test_r8_unassigned_punch_and_mixed_work_weeks_are_flagged(app, hw):
    w = hw
    history_from(app, w, date(2026, 11, 1))
    vacation_each_pay(app, w)
    second_store_job(app, w)
    payroll_store(w, w.loc_a, "2026-01-01")
    for hd in (XMAS, BOXING):
        decide(w, ent(app, w, hd), **NON_WORKING)
    punch(app, w.staff_a, None, t(date(2026, 12, 8), 9), t(date(2026, 12, 8), 17))     # no shift
    e = decide(w, ent(app, w, NYD), **DAY_OFF)
    assert not any("no shift" in a for a in e["actions"])                          # store confirmed: paid there
    with app.app_context():
        from models import PayrollStoreAssignment
        PayrollStoreAssignment.query.delete()
        db.session.commit()
    e = get_ent(w, e["ent_id"])
    assert any("no shift" in a for a in e["actions"])                              # unconfirmed: which store?
    payroll_store(w, w.loc_a, "2026-01-01")
    with app.app_context():
        TimeEntry.query.filter_by(user_id=w.staff_a, shift_id=None).delete()
        LaborPolicy.query.get(w.loc_a2).week_start_day = 6
        db.session.commit()
    entry(app, w.staff_a, t(date(2026, 12, 9), 9), t(date(2026, 12, 9), 17), shift_loc=w.loc_a2, w=w)
    e = get_ent(w, e["ent_id"])
    assert any("work week" in a for a in e["actions"])


# ═════════════════════════════════════════════════════════════════════════════════════════════
# N1 (found during M7.1, not in the review): hours recorded before the employment start date were
# silently counted as "verified zero" days, giving a final $0.00. They must go to review.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_n1_hours_before_the_start_date_are_not_a_verified_zero(app, hw):
    w = hw
    history_from(app, w, date(2026, 11, 1))
    vacation_each_pay(app, w)
    for hd in (XMAS, BOXING):
        decide(w, ent(app, w, hd), **NON_WORKING)
    entry(app, w.staff_a, t(date(2026, 12, 21), 9), t(date(2026, 12, 21), 17), shift_loc=w.loc_a, w=w)
    with app.app_context():
        Employment.query.filter_by(user_id=w.staff_a).first().start_date = date(2026, 12, 27)   # wrong start date
        db.session.commit()
    e = decide(w, ent(app, w, NYD), **DAY_OFF)
    assert e["holiday_component"]["holiday_pay"] is None and e["status"] == "needs_review"
    assert any("before the employment start date" in a for a in e["actions"])



# ═════════════════════════════════════════════════════════════════════════════════════════════
# Evidence: multi-store (worked at Uptown, paid at Downtown) and a substitute day, end to end.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_m71_multistore_and_substitute_end_to_end(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00", ref="PAY-REF-ms")
    second_store_job(app, w)
    payroll_store(w, w.loc_a, "2026-01-01")
    vacation_each_pay(app, w)
    with app.app_context():
        mgr_up = w._user("up.mgr@a.test", "Uma Uptown", w.comp_a, w.loc_a2, w._role(w.loc_a2, "Manager"), rate=25)
        db.session.commit()
    # Jan 1 worked 8 h at Uptown, required at premium; pay store Downtown
    punch(app, w.staff_a, shift_only(app, w, NYD, loc=w.loc_a2), t(NYD, 9), t(NYD, 17))
    nyd = ent(app, w, NYD)
    decide(w, nyd, ordinary_working_day=True, on_vacation=False, work_arrangement="required", compensation="premium",
           qualification="met", note=MET_NOTE)
    pid_up, up = sheet(w, NYD, loc=w.loc_a2, who=mgr_up)
    pid_down, down = sheet(w, NYD)
    # Uptown: 8 premium h x $20 x 1.5 = $240.00, no holiday pay. Downtown: ($3,200 + $128) / 20 = $166.40
    assert (up["premium_pay"], up["holiday_pay"], down["holiday_pay"]) == ("240.00", "0.00", "166.40")
    approve(w, pid_down)
    r = w.client.post(f"/compliance/pay-periods/{pid_up}/approve", json={"user_id": w.staff_a}, headers=w.headers(mgr_up))
    assert r.status_code == 200, r.get_json()
    others_decided(app, w, NYD)
    close(w, pid_down)
    text_down = export(w, pid_down)
    assert csv_row(text_down, w.staff_a)["holiday_pay"] == "166.40"
    dump_evidence(app, w, "multistore_downtown_paystore", pid_down, w.staff_a, text_down)
    # Uptown (the store where the hours were worked) closes too: its export carries the premium, not holiday pay.
    with app.app_context():
        up_ent = HolidayService().ensure(w.comp_a, mgr_up, NYD).ent_id
    r = put(w, f"/compliance/holidays/{up_ent}/decision", NON_WORKING, who=mgr_up)
    assert r.status_code == 200, r.get_json()
    r = w.client.post(f"/compliance/pay-periods/{pid_up}/close", headers=w.headers(mgr_up))
    assert r.status_code == 200, r.get_json()
    text_up = w.client.get(f"/compliance/pay-periods/{pid_up}/export.csv", headers=w.headers(mgr_up)).get_data(as_text=True)
    up_row = csv_row(text_up, w.staff_a)
    assert (up_row["premium_pay"], up_row["holiday_pay"], up_row["total_pay"]) == ("240.00", "0.00", "240.00")
    dump_evidence(app, w, "multistore_uptown_worked", pid_up, w.staff_a, text_up, who=mgr_up)
    # Boxing Day (Sat): non-working day -> substitute Feb 12, statement given before the holiday
    box = ent(app, w, BOXING)
    decide(w, box, **NON_WORKING)
    put(w, f"/compliance/holidays/{box}/substitute", {"substitute_date": "2027-02-12", "statement_given_on": "2026-12-20"})
    for k in range(4):                      # Jan 11 - Feb 7 at Downtown: Mon-Thu 8 h = $640 a week
        for dd in range(4):
            d = date(2027, 1, 11) + timedelta(weeks=k, days=dd)
            entry(app, w.staff_a, t(d, 9), t(d, 17), shift_loc=w.loc_a, w=w)
    for k in range(4):
        pid, _ = sheet(w, date(2027, 1, 11) + timedelta(weeks=k))
        approve(w, pid)
    pid_feb, feb = sheet(w, date(2027, 2, 12))
    # $2,560 + 4% = $102.40 -> ($2,560 + $102.40) / 20 = $133.12, once, in the Feb 8-14 period
    assert feb["holiday_pay"] == "133.12" and feb["holiday_blockers"] == [], feb["holiday_blockers"]
    approve(w, pid_feb)
    close(w, pid_feb)
    text_feb = export(w, pid_feb)
    assert csv_row(text_feb, w.staff_a)["holiday_pay"] == "133.12"
    assert "Boxing Day 2026-12-26 (substitute 2027-02-12)" in csv_row(text_feb, w.staff_a)["holiday_detail"]
    dump_evidence(app, w, "substitute_feb12_weekly", pid_feb, w.staff_a, text_feb)


# ═════════════════════════════════════════════════════════════════════════════════════════════
# N2 (found during M7.1; pre-existing since M6): a punch with no shift, for an employee with jobs at
# two stores, was listed and paid on BOTH stores' timesheets. It must block approval at both until
# it is attached to a shift, so it can't be paid twice.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_n2_shiftless_punch_of_a_multi_store_employee_cant_be_approved_twice(app, hw):
    w = hw
    second_store_job(app, w)
    punch(app, w.staff_a, None, t(date(2026, 12, 8), 9), t(date(2026, 12, 8), 17))
    with app.app_context():
        mgr_up = w._user("up.mgr@a.test", "Uma Uptown", w.comp_a, w.loc_a2, w._role(w.loc_a2, "Manager"), rate=25)
        db.session.commit()
    pid_down, down = sheet(w, date(2026, 12, 8))
    pid_up, up = sheet(w, date(2026, 12, 8), loc=w.loc_a2, who=mgr_up)
    for ts in (down, up):
        assert ts["can_approve"] is False and any("no shift" in b for b in ts["approval_blockers"]), ts["approval_blockers"]
    approve(w, pid_down, expect=400)
    r = w.client.post(f"/compliance/pay-periods/{pid_up}/approve", json={"user_id": w.staff_a}, headers=w.headers(mgr_up))
    assert r.status_code == 400
    # With a confirmed primary payroll store, the punch is paid there once and listed nowhere else.
    payroll_store(w, w.loc_a, "2026-01-01")
    _, down = sheet(w, date(2026, 12, 8))
    _, up = sheet(w, date(2026, 12, 8), loc=w.loc_a2, who=mgr_up)
    assert (down["worked_hours"], down["regular_pay"], up["worked_hours"]) == (8.0, "160.00", 0.0)
    approve(w, pid_down)
