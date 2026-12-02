"""Workforce Rules Engine API: store policy, classifications, evaluating real time entries,
tenant isolation and permissions."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from extensions import db
from models import (BreakEntry, ComplianceAudit, Employment, Location, Role, TimeEntry)

TZ = ZoneInfo("America/Toronto")
WEEK = "2026-11-02"


@pytest.fixture
def toronto(app, world):
    with app.app_context():
        for loc in (world.loc_a, world.loc_a2):
            Location.query.get(loc).timezone = "America/Toronto"
        db.session.commit()
    return world


def emp_id(app, user_id, loc_id):
    with app.app_context():
        return Employment.query.filter_by(user_id=user_id, location_id=loc_id).first().emp_id


def entry(app, user_id, day, h1, h2, meal_at=None, meal=30, kind="eating", shift_id=None):
    with app.app_context():
        start = datetime(2026, 11, day, h1, tzinfo=TZ)
        t = TimeEntry(user_id=user_id, shift_id=shift_id, clock_in=start,
                      clock_out=datetime(2026, 11, day, h2, tzinfo=TZ), total_minutes=(h2 - h1) * 60)
        db.session.add(t)
        db.session.flush()
        if meal_at is not None:
            bs = datetime(2026, 11, day, meal_at, tzinfo=TZ)
            db.session.add(BreakEntry(entry_id=t.entry_id, break_start=bs, break_end=bs + timedelta(minutes=meal),
                                      duration_minutes=meal, kind=kind))
        db.session.commit()
        return t.entry_id


def ten_hour_week(app, user_id, kind="eating"):
    return [entry(app, user_id, d, 8, 18, meal_at=13, kind=kind) for d in range(2, 7)]


def evaluate(client, world, user, **params):
    q = "&".join(f"{k}={v}" for k, v in {"location_id": world.loc_a, "week_start": WEEK, **params}.items())
    return client.get(f"/compliance/evaluate?{q}", headers=world.headers(user))


def findings(body, user_id):
    emp = next(e for e in body["employees"] if e["user_id"] == user_id)
    return emp, sorted(f["code"] for f in emp["findings"])


# ── Rules ──────────────────────────────────────────────────────────────────────

def test_rules_endpoint_lists_numbers_and_sources(client, world):
    body = client.get("/compliance/rules", headers=world.headers(world.staff_a)).get_json()
    assert body["jurisdiction"] == "CA-ON" and body["numbers"]["overtime_after_hours"] == 44
    assert all(r["url"].startswith("https://www.ontario.ca/") for r in body["rules"])
    assert "not legal advice" in body["disclaimer"].lower()


# ── Policy ─────────────────────────────────────────────────────────────────────

def test_policy_defaults_update_audit_and_permissions(app, client, toronto):
    w = toronto
    h = w.headers(w.manager_a)
    got = client.get(f"/compliance/policy?location_id={w.loc_a}", headers=h).get_json()
    assert got["configured"] is False and got["jurisdiction"] == "CA-ON" and got["week_start_day"] == 0
    assert got["timezone"] == "America/Toronto"
    res = client.put("/compliance/policy", json={"location_id": w.loc_a, "workplace_type": "factory",
                                                 "regular_workday_hours": 9}, headers=h)
    assert res.status_code == 200 and res.get_json()["workplace_type"] == "factory"
    with app.app_context():
        audit = ComplianceAudit.query.filter_by(subject="policy").one()
        assert audit.changed_by == w.manager_a and audit.new_value["regular_workday_hours"] == 9.0
    bad = [{"week_start_day": 9}, {"workplace_type": "moon"}, {"regular_workday_hours": 7},
           {"jurisdiction": "CA-QC"}]
    for b in bad:
        assert client.put("/compliance/policy", json={"location_id": w.loc_a, **b}, headers=h).status_code == 400
    assert client.put("/compliance/policy", json={"location_id": w.loc_a, "workplace_type": "other"},
                      headers=w.headers(w.staff_a)).status_code == 403
    assert client.get(f"/compliance/policy?location_id={w.loc_a}", headers=w.headers(w.owner_b)).status_code == 403


def test_supervisor_can_view_but_not_change(app, client, toronto):
    w = toronto
    with app.app_context():
        sup_role = Role(name="Supervisor", location_id=w.loc_a, is_system=True)
        db.session.add(sup_role)
        db.session.flush()
        Employment.query.filter_by(user_id=w.staff_a2, location_id=w.loc_a).first().role_id = sup_role.role_id
        db.session.commit()
    h = w.headers(w.staff_a2)
    assert client.get(f"/compliance/policy?location_id={w.loc_a}", headers=h).status_code == 200
    assert client.put("/compliance/policy", json={"location_id": w.loc_a, "workplace_type": "factory"},
                      headers=h).status_code == 403
    assert evaluate(client, w, w.staff_a2).status_code == 200


# ── Classification ─────────────────────────────────────────────────────────────

def test_classification_update_audit_and_permissions(app, client, toronto):
    w = toronto
    eid = emp_id(app, w.staff_a, w.loc_a)
    h = w.headers(w.manager_a)
    # An exemption needs the duties test confirmed, with the reason (pilot QA audit)
    no_confirm = client.put(f"/compliance/classification/{eid}", json={"labor_classification": "manager_supervisor"},
                            headers=h)
    assert no_confirm.status_code == 400 and "supervisory or managerial" in no_confirm.get_json()["error"]
    short = client.put(f"/compliance/classification/{eid}", json={"labor_classification": "manager_supervisor",
                                                                  "duties_confirmed": True, "duties_basis": "manager"}, headers=h)
    assert short.status_code == 400
    res = client.put(f"/compliance/classification/{eid}", json={
        "labor_classification": "manager_supervisor", "duties_confirmed": True,
        "duties_basis": "Runs the evening shift: schedules, approvals, cash-out; covers the line only when someone is sick.",
        "daily_hours_agreement": 10, "is_student": False,
        "split_eating_agreement": True, "birth_date": "2001-04-05"}, headers=h)
    assert res.status_code == 200, res.get_json()
    body = res.get_json()
    assert body["labor_classification"] == "manager_supervisor" and body["daily_hours_agreement"] == 10.0
    assert body["birth_date"] == "2001-04-05" and body["classification_confirmed"] is True
    assert body["classification_confirmed_by"] == w.manager_a and body["classification_basis"].startswith("Runs the evening")
    with app.app_context():
        assert ComplianceAudit.query.filter_by(subject="classification", subject_id=eid).count() == 1
    # Back to standard clears the confirmation
    back = client.put(f"/compliance/classification/{eid}", json={"labor_classification": "standard"}, headers=h).get_json()
    assert back["classification_confirmed"] is True and back["classification_basis"] is None
    with app.app_context():
        assert ComplianceAudit.query.filter_by(subject="classification", subject_id=eid).count() == 2
    for b in [{"labor_classification": "boss"}, {"daily_hours_agreement": 30}, {"weekly_hours_agreement": 40},
              {"birth_date": "soon"}]:
        assert client.put(f"/compliance/classification/{eid}", json=b, headers=h).status_code == 400
    assert client.put(f"/compliance/classification/{eid}", json={"is_student": True},
                      headers=w.headers(w.staff_a)).status_code == 403
    assert client.put(f"/compliance/classification/{eid}", json={"is_student": True},
                      headers=w.headers(w.owner_b)).status_code == 403
    # employees can read their own
    assert client.get(f"/compliance/classification/{eid}", headers=w.headers(w.staff_a)).status_code == 200
    assert client.get(f"/compliance/classification/{eid}", headers=w.headers(w.staff_a2)).status_code == 403


# ── Evaluate ───────────────────────────────────────────────────────────────────

def test_evaluate_real_entries_overtime_and_daily_limit(app, client, toronto):
    w = toronto
    ten_hour_week(app, w.staff_a)
    res = evaluate(client, w, w.manager_a)
    assert res.status_code == 200, res.get_json()
    emp, codes = findings(res.get_json(), w.staff_a)
    assert emp["worked_hours"] == 47.5 and emp["overtime_hours"] == 3.5 and emp["regular_hours"] == 44.0
    assert codes.count("ON.HOURS.DAILY") == 5 and "ON.OT.WEEKLY" in codes
    assert res.get_json()["counts"]["exception"] == 5
    # with a signed 10-hour daily agreement only the overtime calculation stays
    client.put(f"/compliance/classification/{emp_id(app, w.staff_a, w.loc_a)}",
               json={"daily_hours_agreement": 10}, headers=w.headers(w.manager_a))
    emp, codes = findings(evaluate(client, w, w.manager_a).get_json(), w.staff_a)
    assert codes == ["ON.OT.WEEKLY"]


def test_untyped_old_breaks_are_read_by_length(app, client, toronto):
    w = toronto
    ten_hour_week(app, w.staff_a, kind=None)                          # 30-minute breaks, no kind
    emp, _ = findings(evaluate(client, w, w.manager_a).get_json(), w.staff_a)
    assert emp["eating_minutes"] == 150 and emp["worked_hours"] == 47.5


def test_hours_at_another_store_of_the_same_employer_count(app, client, toronto):
    w = toronto
    with app.app_context():
        db.session.add(Employment(user_id=w.staff_a, comp_id=w.comp_a, location_id=w.loc_a2,
                                  role_id=w.role_barista, status="active", hourly_rate=20))
        db.session.commit()
    for d in range(2, 6):
        entry(app, w.staff_a, d, 8, 18, meal_at=13)                   # 38 h at Downtown
    other = w.shift(w.loc_a2, datetime(2026, 11, 7, 13, tzinfo=TZ), hours=8, assign=[w.staff_a], status="published")
    entry(app, w.staff_a, 7, 8, 16, meal_at=12, shift_id=other)       # +7.5 h at Uptown
    emp, _ = findings(evaluate(client, w, w.manager_a).get_json(), w.staff_a)
    assert emp["worked_hours"] == 45.5 and emp["overtime_hours"] == 1.5


def test_employee_sees_only_their_own_week(app, client, toronto):
    w = toronto
    ten_hour_week(app, w.staff_a)
    mine = evaluate(client, w, w.staff_a, user_id=w.staff_a)
    assert mine.status_code == 200 and [e["user_id"] for e in mine.get_json()["employees"]] == [w.staff_a]
    assert evaluate(client, w, w.staff_a).status_code == 403
    assert evaluate(client, w, w.staff_a, user_id=w.staff_a2).status_code == 403
    me = client.get(f"/compliance/me?week_start={WEEK}", headers=w.headers(w.staff_a))
    assert me.status_code == 200 and me.get_json()["overtime_hours"] == 3.5


def test_other_companies_are_invisible(app, client, toronto):
    w = toronto
    ten_hour_week(app, w.staff_a)
    assert evaluate(client, w, w.owner_b).status_code == 403
    assert evaluate(client, w, w.owner_b, user_id=w.staff_a).status_code == 403
    res = client.get(f"/compliance/evaluate?location_id={w.loc_b}&week_start={WEEK}", headers=w.headers(w.owner_b))
    assert res.status_code == 200 and all(e["user_id"] != w.staff_a for e in res.get_json()["employees"])
