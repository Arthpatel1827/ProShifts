"""M7.1 follow-up review (Dec 28, 2026): findings R9-R13 and the approved product decisions.

Written and run against 19256069 before any fix; the report lists the before results.
Every number is worked out by hand in the comment beside it. Synthetic data only.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from extensions import db
from models import Employment, HolidayEntitlement, PayPeriod, PayrollStoreAssignment, TimeEntry, TimesheetApproval
from utils import timezones as tzu
from tests.test_m71_review import (DAY_OFF, MET_NOTE, NON_WORKING, close, csv_row, export, others_decided,
                                   payroll_store, punch, put, second_store_job, shift_only)
from tests.test_public_holidays import (BOXING, NYD, UTC, XMAS, approve, decide, ent, entry, get_ent,  # noqa: F401
                                        history_from, hw, record, sheet, t)

PREMIUM = dict(ordinary_working_day=True, on_vacation=False, work_arrangement="required", compensation="premium",
               qualification="met", note=MET_NOTE, holiday_work="completed")


def uptown_manager(app, w):
    with app.app_context():
        u = w._user("up.mgr@a.test", "Uma Uptown", w.comp_a, w.loc_a2, w._role(w.loc_a2, "Manager"), rate=25)
        db.session.commit()
    return u


# ═════════════════════════════════════════════════════════════════════════════════════════════
# R9. Premium pay keeps the actual statutory minutes; actual and payable minutes are shown apart.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def _premium_shift(app, w, payable_out):
    sid = shift_only(app, w, NYD)
    punch(app, w.staff_a, sid, t(NYD, 9), t(NYD, 17), payable_clock_out=payable_out)
    decide(w, ent(app, w, NYD), **PREMIUM)
    _, ts = sheet(w, NYD)
    return ts, ts["entries"][0]


def test_r9_rounded_back_five_minutes_keeps_480_premium_minutes(app, hw):
    ts, row = _premium_shift(app, hw, t(NYD, 16, 55))
    # Actual work 480 min x $20 x 1.5 / 60 = $240.00 (not 475 min = $237.50)
    assert (ts["premium_pay"], ts["regular_pay"]) == ("240.00", "0.00")
    assert (row["actual_minutes"], row["payable_minutes"], row["premium_minutes"]) == (480, 475, 480)


def test_r9_rounded_forward_five_minutes_pays_the_longer_time(app, hw):
    ts, row = _premium_shift(app, hw, t(NYD, 17, 5))
    # Payable 485 min is longer than actual: paid, never less than actual: 485 / 60 x $30 = $242.50
    assert ts["premium_pay"] == "242.50"
    assert (row["actual_minutes"], row["payable_minutes"], row["premium_minutes"]) == (480, 485, 485)


# ═════════════════════════════════════════════════════════════════════════════════════════════
# R10. A backdated primary payroll store never duplicates or loses approved ordinary earnings.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_r10_backdated_store_change_never_duplicates_or_loses_the_160(app, hw):
    w = hw
    second_store_job(app, w)
    payroll_store(w, w.loc_a, "2026-01-01")
    mgr_up = uptown_manager(app, w)
    dec8 = date(2026, 12, 8)
    punch(app, w.staff_a, None, t(dec8, 9), t(dec8, 17))                        # 8 h x $20 = $160, no shift
    pid_a, a = sheet(w, dec8)
    assert (a["worked_hours"], a["regular_pay"]) == (8.0, "160.00")
    approve(w, pid_a)
    close(w, pid_a)
    csv_a = export(w, pid_a)
    # Backdating Store B to before the punch would move approved earnings: refused.
    r = w.client.post("/compliance/payroll-stores", json={"location_id": w.loc_a, "user_id": w.staff_a,
                                                          "pay_location_id": w.loc_a2, "effective_from": "2026-12-01"},
                      headers=w.headers(w.owner_a))
    assert r.status_code == 400 and "approved" in r.get_json()["error"], r.get_json()
    # Even if an assignment appears by another route, the approved punch isn't paid again.
    with app.app_context():
        db.session.add(PayrollStoreAssignment(comp_id=w.comp_a, user_id=w.staff_a, location_id=w.loc_a2,
                                              effective_from=date(2026, 12, 1), set_by=w.owner_a,
                                              set_at=datetime.utcnow()))
        db.session.commit()
    pid_b, b = sheet(w, dec8, loc=w.loc_a2, who=mgr_up)
    assert (b["worked_hours"], b["regular_pay"]) == (0.0, "0.00")
    _, a_again = sheet(w, dec8)
    assert a_again["approved_totals"]["regular_pay"] == "160.00"               # the approval still pays it
    assert export(w, pid_a) == csv_a
    # Store B approves and closes its own period: the combined total stays $160, once.
    r = w.client.post(f"/compliance/pay-periods/{pid_b}/approve", json={"user_id": w.staff_a}, headers=w.headers(mgr_up))
    assert r.status_code == 200, r.get_json()
    assert w.client.post(f"/compliance/pay-periods/{pid_b}/close", headers=w.headers(mgr_up)).status_code == 200
    csv_b = w.client.get(f"/compliance/pay-periods/{pid_b}/export.csv", headers=w.headers(mgr_up)).get_data(as_text=True)
    with app.app_context():
        snaps = [a.snapshot for a in TimesheetApproval.query.filter_by(user_id=w.staff_a).all()]
    assert sum(Decimal(x["regular_pay"]) for x in snaps) == Decimal("160.00")
    pay_a = Decimal(csv_row(csv_a, w.staff_a)["regular_pay"])
    pay_b = sum(Decimal(r["regular_pay"]) for r in __import__("csv").DictReader(__import__("io").StringIO(csv_b))
                if r["employee_id"] == str(w.staff_a))
    assert (pay_a, pay_b, pay_a + pay_b) == (Decimal("160.00"), Decimal("0"), Decimal("160.00"))
    import os
    if os.environ.get("M7_EVIDENCE_DIR"):                                       # report evidence; synthetic
        d = os.environ["M7_EVIDENCE_DIR"]
        open(os.path.join(d, "r10_store_a_closed.csv"), "w").write(csv_a.replace("Sam Staff", "Employee A"))
        open(os.path.join(d, "r10_store_b_closed.csv"), "w").write(csv_b.replace("Sam Staff", "Employee A"))


def test_r10_backdated_change_is_allowed_after_the_last_approved_date(app, hw):
    w = hw
    second_store_job(app, w)
    payroll_store(w, w.loc_a, "2026-01-01")
    dec8 = date(2026, 12, 8)
    punch(app, w.staff_a, None, t(dec8, 9), t(dec8, 17))
    pid_a, _ = sheet(w, dec8)
    approve(w, pid_a)
    payroll_store(w, w.loc_a2, "2026-12-14")                                    # after the approved week: fine


# ═════════════════════════════════════════════════════════════════════════════════════════════
# R11. Payments aimed at approved or closed periods are carried forward, once, by an owner.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def _close_empty_week(w, d):
    pid, _ = sheet(w, d)
    close(w, pid)
    return pid


def test_r11_provider_pay_date_in_a_closed_period_is_carried_forward_once(app, hw):
    w = hw
    jan4 = _close_empty_week(w, date(2027, 1, 4))                                # Jan 4-10 closed, no holiday pay
    before = export(w, jan4)
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, room_and_board=True)
    body = {"amount": "171.25", "reference": "PROV-9", "pay_date": "2027-01-05"}
    assert put(w, f"/compliance/holidays/{ent_id}/external", body).status_code == 403      # a manager can't
    e = put(w, f"/compliance/holidays/{ent_id}/external", body, who=w.owner_a).get_json()
    assert e["status"] == "resolved_external"
    assert export(w, jan4) == before                                            # the closed export is untouched
    pid, ts = sheet(w, date(2027, 1, 11))                                       # paid in the next open period
    part = next(p for i in ts["holidays"] for p in i["payable"])
    assert (ts["holiday_pay"], part["carried_from"]) == ("171.25", "2027-01-05")
    _, nyd = sheet(w, NYD)
    assert nyd["holiday_pay"] == "0.00"
    approve(w, pid)
    others_decided(app, w, NYD)
    close(w, pid)
    text = export(w, pid)
    row = csv_row(text, w.staff_a)
    assert (row["holiday_pay"], row["total_pay"]) == ("171.25", "171.25")
    assert "carried from 2027-01-05" in row["holiday_detail"] and text.count("PROVIDER") == 1   # paid once


def test_r11_substitute_moved_into_an_approved_period_is_carried_forward(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    ent_id = ent(app, w, BOXING)
    decide(w, ent_id, **NON_WORKING)
    jan11 = date(2027, 1, 11)
    pid_jan11, snap0 = sheet(w, jan11)
    approve(w, pid_jan11)
    # Substitute on Tue Jan 12, inside the approved Jan 11-17 week. Its amount isn't the point here
    # (its window Dec 14 - Jan 10 needs records); where it is paid is.
    with app.app_context():
        for e in Employment.query.filter_by(user_id=w.staff_a).all():
            e.vacation_pay_method, e.vacation_pay_percent = "each_pay", Decimal("4")
        db.session.commit()
    e = put(w, f"/compliance/holidays/{ent_id}/substitute", {"substitute_date": "2027-01-12",
                                                             "statement_given_on": "2026-12-20"}, who=w.owner_a).get_json()
    _, jan11_again = sheet(w, jan11)
    assert jan11_again["approved_totals"]["holiday_pay"] == "0.00"              # approved snapshot unchanged
    _, jan18 = sheet(w, date(2027, 1, 18))
    parts = [p for i in jan18["holidays"] for p in i["payable"]]
    assert parts and parts[0]["carried_from"] == "2027-01-12"                    # paid next period, once


def test_r11_employment_end_inside_a_closed_period_still_pays_out(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **NON_WORKING)                                            # substitute not yet scheduled
    jan4 = _close_empty_week(w, date(2027, 1, 4))
    with app.app_context():
        for e in Employment.query.filter_by(user_id=w.staff_a).all():
            e.status, e.end_date = "terminated", date(2027, 1, 6)                # ended inside the closed week
        db.session.commit()
    _, ts = sheet(w, date(2027, 1, 11))
    parts = [p for i in ts["holidays"] for p in i["payable"]]
    # s. 32 payout anchored to Jan 1: ($3,200 + $128) / 20 = $166.40, carried from Jan 6
    assert parts and (parts[0]["holiday_pay"], parts[0]["carried_from"]) == ("166.40", "2027-01-06")


def test_r11_close_revalidates_every_financial_component(app, hw):
    w = hw
    dec7 = date(2026, 12, 7)
    entry(app, w.staff_a, t(dec7, 9), t(dec7, 17), shift_loc=w.loc_a, w=w)      # $160
    pid, _ = sheet(w, dec7)
    approve(w, pid)
    with app.app_context():
        Employment.query.filter_by(user_id=w.staff_a).first().hourly_rate = Decimal("25")
        db.session.commit()
    r = close(w, pid, expect=400)
    assert "changed after approval" in r["error"] and "regular pay" in r["error"]


def test_r11_close_rechecks_blockers_that_appeared_after_approval(app, hw):
    w = hw
    dec7 = date(2026, 12, 7)
    entry(app, w.staff_a, t(dec7, 9), t(dec7, 17), shift_loc=w.loc_a, w=w)
    pid, _ = sheet(w, dec7)
    approve(w, pid)
    with app.app_context():                                                     # an open punch, added afterwards
        db.session.add(TimeEntry(user_id=w.staff_a, clock_in=t(date(2026, 12, 9), 9)))
        db.session.commit()
    r = close(w, pid, expect=400)
    assert "Sam Staff" in r["error"]


# ═════════════════════════════════════════════════════════════════════════════════════════════
# R12. App roles are not employment facts: owners who are employees are evaluated; unknown -> review.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_r12_owner_with_a_job_is_listed_and_needs_the_employee_question(app, hw):
    w = hw
    r = w.client.get(f"/compliance/holidays?location_id={w.loc_a}&start=2027-01-01&end=2027-01-01",
                     headers=w.headers(w.owner_a)).get_json()
    owner = next((i for h in r["holidays"] for i in h["employees"] if i["user_id"] == w.owner_a), None)
    assert owner is not None and owner["status"] == "needs_review"
    assert any("employee" in a.lower() for a in owner["actions"])
    e = decide(w, owner["ent_id"], is_employee=False, note="Shareholder-director, not on payroll (synthetic)")
    assert (e["status"], e["decision"]["path"]) == ("not_owed", "NOT_AN_EMPLOYEE")
    e = decide(w, owner["ent_id"], is_employee=True, **DAY_OFF)
    assert e["decision"]["path"] == "S26_DAY_OFF"


def test_r12_staff_and_gms_are_employees_without_the_question(app, hw):
    w = hw
    e = get_ent(w, ent(app, w, NYD))
    assert not any("employee under" in a.lower() for a in e["actions"])


def test_r12_no_owner_decision_attributed_in_code():
    import inspect
    from services import holiday_service
    assert "owner decision, Dec 28" not in inspect.getsource(holiday_service)


# ═════════════════════════════════════════════════════════════════════════════════════════════
# Approved decision: previews during the period; final approval only after it ends (store time).
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_final_approval_waits_for_the_period_end_in_store_time(app, hw, monkeypatch):
    w = hw
    now = [datetime(2027, 1, 4, 3, 0, tzinfo=UTC)]                              # Jan 3, 22:00 in Toronto
    monkeypatch.setattr(tzu, "utc_now", lambda: now[0])
    dec28 = date(2026, 12, 28)
    entry(app, w.staff_a, t(dec28, 9), t(dec28, 17), shift_loc=w.loc_a, w=w)
    pid, ts = sheet(w, dec28)
    assert ts["regular_pay"] == "160.00"                                         # the preview works
    assert ts["can_approve"] is False and any("ends" in b for b in ts["approval_blockers"])
    r = w.client.post(f"/compliance/pay-periods/{pid}/approve", json={"user_id": w.staff_a},
                      headers=w.headers(w.owner_a))
    assert r.status_code == 400 and "2027-01-03" in r.get_json()["error"]
    now[0] = datetime(2027, 1, 4, 5, 30, tzinfo=UTC)                            # Jan 4, 00:30 in Toronto
    _, ts = sheet(w, dec28)
    assert not any("ends" in b for b in ts["approval_blockers"])


# ═════════════════════════════════════════════════════════════════════════════════════════════
# R13. Draft statements vs delivered copies, with versions that never change.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_r13_draft_and_delivered_statement_versions(app, hw, monkeypatch):
    w = hw
    monkeypatch.setattr(tzu, "utc_now", lambda: datetime(2026, 12, 20, 17, tzinfo=UTC))
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, ordinary_working_day=False, on_vacation=False, work_arrangement="none")
    path = f"/compliance/holidays/{ent_id}/substitute"
    url = f"/compliance/holidays/{ent_id}/statement"
    get = lambda q="": w.client.get(url + q, headers=w.headers(w.manager_a)).get_data(as_text=True)  # noqa: E731
    put(w, path, {"substitute_date": "2027-02-12"})
    draft = get()
    assert "DRAFT" in draft and "Friday February 12, 2027" in draft
    e = put(w, path, {"statement_given_on": "2026-12-20"}).get_json()
    v1 = e["substitute_component"]["statements"][0]
    assert (v1["version"], v1["substitute_date"], v1["given_on"]) == (1, "2027-02-12", "2026-12-20") and v1["sha256"]
    delivered = get()
    assert "DRAFT" not in delivered and "Given to the employee on Sunday December 20, 2026" in delivered
    put(w, path, {"substitute_date": "2027-02-19"})
    assert "DRAFT" in get() and "February 19, 2027" in get()
    old = get("?version=1")
    assert old == delivered                                                      # the delivered copy never changes
    e = put(w, path, {"statement_given_on": "2026-12-20"}).get_json()
    assert [s["version"] for s in e["substitute_component"]["statements"]] == [1, 2]
    assert e["substitute_component"]["statements"][0]["superseded"] is True


# ═════════════════════════════════════════════════════════════════════════════════════════════
# Approved decision: demo employees start before the punches the demo tool creates.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_demo_start_dates_precede_generated_punches(app):
    from scripts.dev_data import seed_demo
    with app.app_context():
        seed_demo("owner.person@example.org", "Demo-password-123!", today=date(2026, 12, 28),
                  now=datetime(2026, 12, 28, 17, tzinfo=timezone.utc))
        for e in Employment.query.all():
            first = (TimeEntry.query.filter_by(user_id=e.user_id).order_by(TimeEntry.clock_in).first())
            if first:
                assert e.start_date <= first.clock_in.date(), (e.user_id, e.start_date, first.clock_in)


def test_r11_close_checks_a_gm_with_no_shifts_even_if_never_viewed(app, hw):
    """Found while testing R12: the pay-period people list leaves out owners and GMs, and close
    relied on holiday rows created by an earlier view. A GM with no shifts, owed holiday pay and
    never opened in the review, was closed out unpaid."""
    w = hw
    history_from(app, w, date(2026, 12, 28))
    with app.app_context():
        gm = w._user("gm@a.test", "Gail GM", w.comp_a, w.loc_a, w._role(w.loc_a, "General Manager"), rate=35)
        db.session.commit()
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "5600.00", "224.00", user=gm)
    for u in (w.staff_a, w.staff_a2, w.manager_a):
        decide(w, ent(app, w, NYD, u), **NON_WORKING)                        # everyone else decided
    with app.app_context():
        from services.pay_period_service import PayPeriodService
        pid = PayPeriodService().period_for(w.loc_a, NYD).period_id
        assert HolidayEntitlement.query.filter_by(user_id=gm).count() == 0     # nobody has opened Gail's holiday
    r = w.client.post(f"/compliance/pay-periods/{pid}/close", headers=w.headers(w.owner_a))
    assert r.status_code == 400 and "Gail GM" in r.get_json()["error"], r.get_json()
