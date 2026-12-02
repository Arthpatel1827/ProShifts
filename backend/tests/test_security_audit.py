"""Pilot QA, phase 4: authorization on every /compliance endpoint, for every role, across stores
and companies. The server decides; nothing here relies on what the web or mobile shows."""
from datetime import date, datetime, timedelta, timezone

import pytest

from extensions import db
from models import AppUser, AttendanceException, Employment, PayPeriod, TimeEntry
from services.pay_period_service import PayPeriodService

UTC = timezone.utc
MON = date(2026, 11, 2)


@pytest.fixture
def org(app, client, world):
    """World plus a General Manager and a Supervisor at store A, a manager who only works at
    store A2, and a staff member at company B with a finished shift."""
    w = world
    with app.app_context():
        w.role_gm_a = w._role(w.loc_a, "General Manager")
        w.role_sup_a = w._role(w.loc_a, "Supervisor")
        w.role_mgr_a2 = w._role(w.loc_a2, "Manager")
        w.role_staff_b = w._role(w.loc_b, "Server")
        w.gm_a = w._user("gm@a.test", "Gina GM", w.comp_a, w.loc_a, w.role_gm_a, rate=28)
        w.sup_a = w._user("sup@a.test", "Sue Supervisor", w.comp_a, w.loc_a, w.role_sup_a, rate=22)
        w.mgr_a2 = w._user("mgr2@a.test", "Uma Uptown", w.comp_a, w.loc_a2, w.role_mgr_a2, rate=25)
        w.staff_b = w._user("bo@b.test", "Bo Server", w.comp_b, w.loc_b, w.role_staff_b, rate=19)
        u = AppUser.query.get(w.staff_a)
        u.birth_date = date(2009, 5, 1)
        db.session.commit()
        w.emp_staff_a = Employment.query.filter_by(user_id=w.staff_a).first().emp_id
        w.emp_staff_b = Employment.query.filter_by(user_id=w.staff_b).first().emp_id
    for loc, who in ((w.loc_a, w.manager_a), (w.loc_b, w.owner_b)):
        r = client.put("/compliance/policy", json={"location_id": loc, "pay_frequency": "weekly",
                                                   "pay_period_anchor": "2026-11-02"}, headers=w.headers(who))
        assert r.status_code == 200, r.get_json()
    with app.app_context():
        for uid in (w.staff_a, w.staff_b):
            t = TimeEntry(user_id=uid, clock_in=datetime(2026, 11, 3, 9, tzinfo=UTC),
                          clock_out=datetime(2026, 11, 3, 13, tzinfo=UTC), total_minutes=240)
            db.session.add(t)
        db.session.commit()
        svc = PayPeriodService()
        w.pid_a = svc.period_for(w.loc_a, MON).period_id
        w.pid_b = svc.period_for(w.loc_b, MON).period_id
        exc = AttendanceException(comp_id=w.comp_b, location_id=w.loc_b, user_id=w.staff_b, kind="late_arrival",
                                  severity="warning", occurred_on=MON, status="open", dedupe_key="sec:b", history=[])
        db.session.add(exc)
        db.session.commit()
        w.exc_b = exc.exception_id
    return w


def code(client, w, user, method, path, **kw):
    return getattr(client, method)(path, headers=w.headers(user), **kw).status_code


# ── Tenant isolation: another company's data is never reachable ─────────────────────────────

def test_other_company_timesheet_not_readable_or_approvable(client, org):
    w = org
    r = client.get(f"/compliance/pay-periods/{w.pid_a}/timesheets/{w.staff_b}", headers=w.headers(w.manager_a))
    assert r.status_code in (403, 404), r.get_json()
    body = r.get_json() or {}
    assert "bo@b.test" not in str(body) and "19" not in str(body.get("hourly_rate", ""))
    assert code(client, w, w.manager_a, "post", f"/compliance/pay-periods/{w.pid_a}/approve",
                json={"user_id": w.staff_b}) in (403, 404)


def test_other_company_period_dashboard_export_and_exceptions(client, org):
    w = org
    for path in (f"/compliance/pay-periods/{w.pid_b}", f"/compliance/pay-periods/{w.pid_b}/export.csv",
                 f"/compliance/dashboard?location_id={w.loc_b}", f"/compliance/policy?location_id={w.loc_b}",
                 f"/compliance/exceptions?location_id={w.loc_b}", f"/compliance/evaluate?location_id={w.loc_b}",
                 f"/compliance/classification/{w.emp_staff_b}"):
        assert code(client, w, w.owner_a, "get", path) == 403, path
    assert code(client, w, w.owner_a, "post", f"/compliance/exceptions/{w.exc_b}/status",
                json={"status": "resolved", "note": "x"}) in (403, 404)
    assert code(client, w, w.owner_a, "post", f"/compliance/pay-periods/{w.pid_b}/close") in (403, 404)
    assert code(client, w, w.owner_a, "put", f"/compliance/classification/{w.emp_staff_b}",
                json={"labor_classification": "manager_supervisor"}) == 403


def test_manager_of_other_store_same_company_blocked(client, org):
    w = org
    assert code(client, w, w.mgr_a2, "get", f"/compliance/dashboard?location_id={w.loc_a}") == 403
    assert code(client, w, w.mgr_a2, "get", f"/compliance/pay-periods/{w.pid_a}") == 403
    assert code(client, w, w.mgr_a2, "post", f"/compliance/pay-periods/{w.pid_a}/approve",
                json={"user_id": w.staff_a}) == 403


# ── Role matrix inside one store ─────────────────────────────────────────────────────────────

def test_staff_sees_only_their_own(app, client, org):
    w = org
    with app.app_context():
        emp_a2 = Employment.query.filter_by(user_id=w.staff_a2).first().emp_id
    for path in (f"/compliance/dashboard?location_id={w.loc_a}", f"/compliance/exceptions?location_id={w.loc_a}",
                 f"/compliance/evaluate?location_id={w.loc_a}&user_id={w.staff_a2}",
                 f"/compliance/pay-periods/{w.pid_a}", f"/compliance/pay-periods/{w.pid_a}/timesheets/{w.staff_a2}",
                 f"/compliance/pay-periods/{w.pid_a}/export.csv",
                 f"/compliance/classification/{emp_a2}"):
        assert code(client, w, w.staff_a, "get", path) == 403, path
    assert code(client, w, w.staff_a, "get", "/compliance/me") == 200
    assert code(client, w, w.staff_a, "get", "/compliance/my-timesheet?date=2026-11-03") == 200
    mine = client.get("/compliance/exceptions/mine", headers=w.headers(w.staff_a)).get_json()["exceptions"]
    assert all(e["user_id"] == w.staff_a for e in mine)
    assert code(client, w, w.staff_a, "put", "/compliance/policy", json={"location_id": w.loc_a, "late_grace_minutes": 30}) == 403
    assert code(client, w, w.staff_a, "post", f"/compliance/pay-periods/{w.pid_a}/approve", json={"user_id": w.staff_a}) == 403


def test_supervisor_views_but_cannot_change(client, org):
    w = org
    assert code(client, w, w.sup_a, "get", f"/compliance/dashboard?location_id={w.loc_a}") == 200
    assert code(client, w, w.sup_a, "get", f"/compliance/pay-periods/{w.pid_a}") == 200
    assert code(client, w, w.sup_a, "put", "/compliance/policy", json={"location_id": w.loc_a, "late_grace_minutes": 30}) == 403
    assert code(client, w, w.sup_a, "put", f"/compliance/classification/{w.emp_staff_a}",
                json={"labor_classification": "manager_supervisor"}) == 403
    assert code(client, w, w.sup_a, "post", f"/compliance/pay-periods/{w.pid_a}/approve", json={"user_id": w.staff_a}) == 403
    assert code(client, w, w.sup_a, "post", f"/compliance/pay-periods/{w.pid_a}/close") == 403
    assert code(client, w, w.sup_a, "get", f"/compliance/pay-periods/{w.pid_a}/export.csv") == 403


def test_birth_date_only_for_approvers(client, org):
    w = org
    sup = client.get(f"/compliance/classification/{w.emp_staff_a}", headers=w.headers(w.sup_a)).get_json()
    assert sup.get("birth_date") is None and sup.get("is_minor") is True
    mgr = client.get(f"/compliance/classification/{w.emp_staff_a}", headers=w.headers(w.manager_a)).get_json()
    assert mgr["birth_date"] == "2009-05-01"
    me = client.get(f"/compliance/classification/{w.emp_staff_a}", headers=w.headers(w.staff_a)).get_json()
    assert me["birth_date"] == "2009-05-01"


def test_reopen_owner_and_gm_only(app, client, org):
    w = org
    with app.app_context():
        p = PayPeriod.query.get(w.pid_a)
        p.status = "closed"
        db.session.commit()
    assert code(client, w, w.manager_a, "post", f"/compliance/pay-periods/{w.pid_a}/reopen", json={"reason": "fix"}) == 403
    assert code(client, w, w.sup_a, "post", f"/compliance/pay-periods/{w.pid_a}/reopen", json={"reason": "fix"}) == 403
    assert code(client, w, w.gm_a, "post", f"/compliance/pay-periods/{w.pid_a}/reopen", json={}) == 400
    assert code(client, w, w.gm_a, "post", f"/compliance/pay-periods/{w.pid_a}/reopen", json={"reason": "Missed tip-out"}) == 200
    with app.app_context():
        hist = PayPeriod.query.get(w.pid_a).history
        assert hist[-1]["action"] == "reopened" and hist[-1]["by"] == w.gm_a and hist[-1]["reason"] == "Missed tip-out"


def test_csv_escapes_formulas(app, client, org):
    w = org
    with app.app_context():
        AppUser.query.get(w.staff_a).display_name = '=HYPERLINK("http://evil","x")'
        db.session.commit()
    assert code(client, w, w.manager_a, "post", f"/compliance/pay-periods/{w.pid_a}/approve", json={"user_id": w.staff_a}) == 200
    r = client.post(f"/compliance/pay-periods/{w.pid_a}/close", headers=w.headers(w.manager_a))
    assert r.status_code == 200, r.get_json()
    text = client.get(f"/compliance/pay-periods/{w.pid_a}/export.csv", headers=w.headers(w.manager_a)).get_data(as_text=True)
    assert "'=HYPERLINK" in text and '\n=HYPERLINK' not in text and ',=HYPERLINK' not in text
    assert "2009-05-01" not in text           # no birth dates in payroll
