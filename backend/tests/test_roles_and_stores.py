"""Role levels, General Manager, one-shift loans between stores, transfers, hours & cost.

Owner > General Manager > Manager > Supervisor > team member (utils/roles.py).
"""
from datetime import datetime, timedelta, timezone

import pytest

from extensions import db
from models import (AppUser, Channel, ChannelMember, Employment, Role, Shift, ShiftAssignment,
                    TimeEntry)
from tests.conftest import PASSWORD, next_monday
from utils import roles


# ── helpers ───────────────────────────────────────────────────────────────────
def _role(app, loc_id, name):
    with app.app_context():
        r = Role.query.filter_by(location_id=loc_id, name=name).first()
        if r:
            return r.role_id
        r = Role(name=name, location_id=loc_id, is_system=name in ("Owner", "General Manager", "Manager", "Supervisor", "Staff"))
        db.session.add(r)
        db.session.commit()
        return r.role_id


def _person(app, world, email, loc_id, role_name, rate=20):
    role_id = _role(app, loc_id, role_name)
    with app.app_context():
        from utils.security import hash_password
        u = AppUser(username=email, user_email=email, user_password=hash_password(PASSWORD),
                    is_verified=True, display_name=email.split("@")[0])
        db.session.add(u)
        db.session.flush()
        db.session.add(Employment(user_id=u.user_id, comp_id=world.comp_a, location_id=loc_id,
                                  role_id=role_id, status="active", hourly_rate=rate))
        db.session.commit()
        return u.user_id


def _shift(app, world, loc_id, start, hours=8, role_name=None, assign=(), brk=0):
    role_id = _role(app, loc_id, role_name) if role_name else None
    with app.app_context():
        s = Shift(location_id=loc_id, role_id=role_id, start_time=start,
                  end_time=start + timedelta(hours=hours), status="published", break_minutes=brk)
        db.session.add(s)
        db.session.flush()
        for uid in assign:
            db.session.add(ShiftAssignment(shift_id=s.shift_id, user_id=uid))
        db.session.commit()
        return s.shift_id


def _assign(client, world, caller, shift_id, user_id):
    return client.post(f"/shifts/{shift_id}/assign", headers=world.headers(caller), json={"user_id": user_id})


def _owner_everywhere(app, world):
    """The owner at Uptown too (what the sync gives owner-level people)."""
    from services.rbac_service import sync_owner_level_access
    with app.app_context():
        sync_owner_level_access(world.comp_a)


START = next_monday().replace(tzinfo=timezone.utc) + timedelta(hours=14)


# ── levels ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name, lvl", [("Owner", 5), ("general manager", 4), ("Manager", 3),
                                       ("SUPERVISOR", 2), ("Staff", 1), ("Barista", 1), ("Cook", 1), (None, 1)])
def test_levels(name, lvl):
    assert roles.level(name) == lvl


def test_supervisor_can_work_team_shifts_but_not_manager_shifts(app, client, world):
    sup = _person(app, world, "sup@a.test", world.loc_a, "Supervisor")
    cook = _shift(app, world, world.loc_a, START, role_name="Cook")
    mgr_shift = _shift(app, world, world.loc_a, START + timedelta(days=1), role_name="Manager")
    r = _assign(client, world, world.manager_a, cook, sup)
    assert r.status_code == 200, r.get_json()
    r = _assign(client, world, world.manager_a, mgr_shift, sup)
    assert r.status_code in (400, 409) and "can't work a Manager shift" in str(r.get_json())


def test_manager_can_cover_supervisor_and_team_but_not_general_manager(app, client, world):
    sup_shift = _shift(app, world, world.loc_a, START, role_name="Supervisor")
    gm_shift = _shift(app, world, world.loc_a, START + timedelta(days=2), role_name="General Manager")
    assert _assign(client, world, world.owner_a, sup_shift, world.manager_a).status_code == 200
    r = _assign(client, world, world.owner_a, gm_shift, world.manager_a)
    assert r.status_code in (400, 409)


def test_team_members_cover_other_team_roles_with_a_warning(app, client, world):
    cook = _shift(app, world, world.loc_a, START, role_name="Cook")
    r = _assign(client, world, world.manager_a, cook, world.staff_a)   # a Barista
    assert r.status_code == 200
    assert "this shift is for Cook" in str(r.get_json())
    sup_shift = _shift(app, world, world.loc_a, START + timedelta(days=1), role_name="Supervisor")
    assert _assign(client, world, world.manager_a, sup_shift, world.staff_a).status_code in (400, 409)


def test_roles_with_staff_carries_levels(app, client, world):
    r = client.get(f"/shifts/roles-with-staff?location_id={world.loc_a}", headers=world.headers(world.manager_a))
    groups = {g["role_name"]: g for g in r.get_json()["roles"]}
    assert groups["Manager"]["level"] == 3 and groups["Barista"]["level"] == 1
    assert groups["Manager"]["employees"][0]["level"] == 3


# ── General Manager ───────────────────────────────────────────────────────────
def test_signup_creates_the_general_manager_role(app):
    from services.registration_service import RegistrationService
    assert "General Manager" in RegistrationService.SYSTEM_ROLES


def test_a_new_general_manager_gets_every_store(app, client, world):
    _role(app, world.loc_a, "General Manager")
    r = client.post("/onboarding/invite", headers=world.headers(world.owner_a),
                    json={"email": "gm@a.test", "location_id": world.loc_a, "position": "General Manager"})
    assert r.status_code == 200, r.get_json()
    with app.app_context():
        gm = AppUser.query.filter_by(user_email="gm@a.test").one()
        assert {e.location_id for e in gm.employments if e.status == "active"} == {world.loc_a, world.loc_a2}
        assert all(roles.level(e.role) == roles.GENERAL_MANAGER for e in gm.employments)
        gm_id = gm.user_id
    # owner powers: billing
    r = client.put("/admin/company/plan", headers=world.headers(gm_id), json={"plan": "advanced"})
    assert r.status_code == 200


def test_only_an_owner_can_invite_a_general_manager(app, client, world):
    r = client.post("/onboarding/invite", headers=world.headers(world.manager_a),
                    json={"email": "gm2@a.test", "location_id": world.loc_a, "position": "General Manager"})
    assert r.status_code == 403


def test_general_manager_cannot_change_the_owner(app, client, world):
    _role(app, world.loc_a, "General Manager")
    gm = client.post("/onboarding/invite", headers=world.headers(world.owner_a),
                     json={"email": "gm3@a.test", "location_id": world.loc_a,
                           "position": "General Manager"}).get_json()["result"]["user_id"]
    r = client.put(f"/admin/staff/{world.owner_a}/profile", headers=world.headers(gm), json={"hourly_rate": 1})
    assert r.status_code == 403
    r = client.put(f"/admin/staff/{world.staff_a}/profile", headers=world.headers(gm), json={"hourly_rate": 21})
    assert r.status_code == 200


# ── loans ─────────────────────────────────────────────────────────────────────
def test_owner_borrows_someone_from_another_store_for_one_shift(app, client, world):
    _owner_everywhere(app, world)
    uptown_barista = _person(app, world, "up@a.test", world.loc_a2, "Barista", rate=24)
    shift = _shift(app, world, world.loc_a, START, role_name="Barista")
    r = _assign(client, world, world.owner_a, shift, uptown_barista)
    assert r.status_code == 200, r.get_json()
    with app.app_context():
        a = ShiftAssignment.query.filter_by(shift_id=shift, user_id=uptown_barista).one()
        assert a.loaned_from_location_id == world.loc_a2
        # not added to Downtown's team
        assert not Employment.query.filter_by(user_id=uptown_barista, location_id=world.loc_a).first()
    # costed at their own rate (24), not the default 15
    cost = client.get(f"/shifts/labor-cost?location_id={world.loc_a}&week_start={START.date()}",
                      headers=world.headers(world.owner_a)).get_json()
    assert cost["total_cost"] == pytest.approx(8 * 24)
    # the shift lists the borrowed person by name
    shifts = client.get(f"/shifts/?location_id={world.loc_a}&week_start={START.date()}",
                        headers=world.headers(world.owner_a)).get_json()
    shifts = shifts.get("shifts", shifts)
    a = next(a for s in shifts for a in s["assignments"] if a["user_id"] == uptown_barista)
    assert a["loaned_from_location_id"] == world.loc_a2 and a["name"] == "up"
    # they see it in their own schedule
    mine = client.get(f"/shifts/mine?week_start={START.date()}", headers=world.headers(uptown_barista)).get_json()
    assert shift in [s["shift_id"] for s in mine.get("shifts", mine)]


def test_a_manager_cannot_borrow_from_another_store(app, client, world):
    uptown_barista = _person(app, world, "up2@a.test", world.loc_a2, "Barista")
    shift = _shift(app, world, world.loc_a, START, role_name="Barista")
    r = _assign(client, world, world.manager_a, shift, uptown_barista)
    assert r.status_code in (400, 403, 409)
    assert "not an active employee" in str(r.get_json()).lower()


def test_no_loans_from_another_company(app, client, world):
    _owner_everywhere(app, world)
    shift = _shift(app, world, world.loc_a, START)
    assert _assign(client, world, world.owner_a, shift, world.owner_b).status_code in (400, 403, 409)


def test_a_borrowed_person_keeps_their_level_and_overlap_rules(app, client, world):
    _owner_everywhere(app, world)
    up = _person(app, world, "up3@a.test", world.loc_a2, "Barista")
    _shift(app, world, world.loc_a2, START, assign=[up])   # already working at Uptown
    clash = _shift(app, world, world.loc_a, START + timedelta(hours=2))
    assert _assign(client, world, world.owner_a, clash, up).status_code in (400, 409)
    mgr = _shift(app, world, world.loc_a, START + timedelta(days=1), role_name="Manager")
    assert _assign(client, world, world.owner_a, mgr, up).status_code in (400, 409)


def test_only_owner_level_sees_other_stores_staff(app, client, world):
    _owner_everywhere(app, world)
    _person(app, world, "up4@a.test", world.loc_a2, "Barista")
    url = f"/shifts/roles-with-staff?location_id={world.loc_a}&include_other_stores=1"
    owner = client.get(url, headers=world.headers(world.owner_a)).get_json()
    assert [s["location_id"] for s in owner["other_stores"]] == [world.loc_a2]
    assert "up4" in [e["name"] for e in owner["other_stores"][0]["employees"]]
    mgr = client.get(url, headers=world.headers(world.manager_a)).get_json()
    assert mgr["other_stores"] == []
    # the default answer is unchanged
    plain = client.get(f"/shifts/roles-with-staff?location_id={world.loc_a}", headers=world.headers(world.manager_a))
    assert isinstance(plain.get_json()["roles"], list)


def test_a_borrowed_person_can_clock_in_at_the_other_store(app, client, world):
    _owner_everywhere(app, world)
    up = _person(app, world, "up5@a.test", world.loc_a2, "Barista")
    now = datetime.now(timezone.utc)
    shift = _shift(app, world, world.loc_a, now - timedelta(minutes=5), hours=4)
    assert _assign(client, world, world.owner_a, shift, up).status_code == 200
    r = client.post("/time-entries/clock-in", headers=world.headers(up), json={"shift_id": shift, "latitude": 43.0, "longitude": -79.0})
    assert r.status_code in (200, 201), r.get_json()


# ── transfers ─────────────────────────────────────────────────────────────────
def test_transfer_preview_then_move(app, client, world):
    _owner_everywhere(app, world)
    future = _shift(app, world, world.loc_a, START, assign=[world.staff_a])
    past = _shift(app, world, world.loc_a, datetime.now(timezone.utc) - timedelta(days=3), assign=[world.staff_a])
    url = f"/admin/staff/{world.staff_a}/transfer"
    body = {"from_location_id": world.loc_a, "to_location_id": world.loc_a2}
    prev = client.post(url, headers=world.headers(world.owner_a), json=body).get_json()["preview"]
    assert prev["upcoming_shifts_released"] == 1 and prev["role"] == "Barista"
    with app.app_context():   # preview changed nothing
        assert Employment.query.filter_by(user_id=world.staff_a, location_id=world.loc_a).first()

    r = client.post(url, headers=world.headers(world.owner_a), json={**body, "confirm": True})
    assert r.status_code == 200, r.get_json()
    with app.app_context():
        emps = Employment.query.filter_by(user_id=world.staff_a, status="active").all()
        assert [e.location_id for e in emps] == [world.loc_a2]
        assert emps[0].role.name == "Barista" and float(emps[0].hourly_rate) == 20
        assert not ShiftAssignment.query.filter_by(shift_id=future, user_id=world.staff_a).first()
        assert ShiftAssignment.query.filter_by(shift_id=past, user_id=world.staff_a).first()


def test_only_owner_level_can_transfer(app, client, world):
    _owner_everywhere(app, world)
    r = client.post(f"/admin/staff/{world.staff_a}/transfer", headers=world.headers(world.manager_a),
                    json={"from_location_id": world.loc_a, "to_location_id": world.loc_a2, "confirm": True})
    assert r.status_code == 403


def test_no_transfer_to_another_company(app, client, world):
    _owner_everywhere(app, world)
    r = client.post(f"/admin/staff/{world.staff_a}/transfer", headers=world.headers(world.owner_a),
                    json={"from_location_id": world.loc_a, "to_location_id": world.loc_b, "confirm": True})
    assert r.status_code == 400


# ── hours & cost by employee ──────────────────────────────────────────────────
def test_employee_hours_counts_only_this_store_and_costs_loans_at_their_rate(app, client, world):
    _owner_everywhere(app, world)
    up = _person(app, world, "up6@a.test", world.loc_a2, "Barista", rate=24)
    a = _shift(app, world, world.loc_a, START, hours=8, brk=30, assign=[world.staff_a])
    _shift(app, world, world.loc_a2, START + timedelta(days=1), hours=6, assign=[world.staff_a])  # other store
    loan = _shift(app, world, world.loc_a, START + timedelta(days=2), hours=4)
    assert _assign(client, world, world.owner_a, loan, up).status_code == 200
    with app.app_context():
        s = db.session.get(Shift, a)
        db.session.add(TimeEntry(user_id=world.staff_a, shift_id=a, clock_in=s.start_time,
                                 clock_out=s.end_time, total_minutes=450))
        db.session.commit()

    r = client.get(f"/admin/analytics/employees?location_id={world.loc_a}&week_start={START.date()}",
                   headers=world.headers(world.manager_a))
    assert r.status_code == 200, r.get_json()
    rows = {x["name"]: x for x in r.get_json()["employees"]}
    sam = rows["Sam Staff"]
    assert sam["scheduled_hours"] == 7.5 and sam["worked_hours"] == 7.5      # not the Uptown shift
    assert sam["scheduled_cost"] == pytest.approx(7.5 * 20)
    assert rows["up6"]["loaned_from"] and rows["up6"]["scheduled_cost"] == pytest.approx(4 * 24)
    assert "Olive Owner" not in rows                                          # owner-level left out
    assert r.get_json()["totals"]["scheduled_hours"] == pytest.approx(11.5)


def test_employee_hours_needs_a_manager_here(client, world):
    r = client.get(f"/admin/analytics/employees?location_id={world.loc_a}", headers=world.headers(world.staff_a))
    assert r.status_code == 403
    r = client.get(f"/admin/analytics/employees?location_id={world.loc_b}", headers=world.headers(world.owner_a))
    assert r.status_code == 403
