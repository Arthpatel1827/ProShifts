"""scripts/dev_data.py: the guarded erase and the demo business it loads.

The demo business goes through the app's own services, so these tests also check that what it
creates behaves like real data: the owner can sign in, the schedule is published, worked time
exists for finished shifts, and staff see their own shifts.
"""
import builtins
import getpass
from datetime import date, datetime, timezone

import pytest

from extensions import db
from models import (AppUser, Channel, Company, Employment, Shift, ShiftAssignment, TimeEntry)
from scripts import dev_data

PASSWORD = "Demo-pass-1234"
OWNER = "owner.person@example.org"


@pytest.fixture
def seeded(app):
    with app.app_context():
        info = dev_data.seed_demo(OWNER, PASSWORD, owner_name="Pat Owner")
    return info


def _login(client, email, password=PASSWORD):
    return client.post("/auth/login", json={"email": email, "password": password})


def test_seed_creates_a_working_business(app, client, seeded):
    with app.app_context():
        assert Company.query.count() == 1
        owner = AppUser.query.filter_by(user_email=OWNER).one()
        assert owner.is_verified and owner.display_name == "Pat Owner"
        assert Company.query.one().is_verified
        # owner + the 8 demo staff, everyone verified and employed at the one location
        assert AppUser.query.count() == 1 + len(dev_data.STAFF)
        assert Employment.query.filter_by(status="active").count() == 1 + len(dev_data.STAFF)
        assert all(u.is_verified for u in AppUser.query.all())
        # #general exists and holds every employee
        general = Channel.query.filter_by(channel_type="general").one()
        assert len(general.members) == 1 + len(dev_data.STAFF)
        assert Shift.query.count() == seeded["shifts"] > 0
        assert Shift.query.filter(Shift.status != "published").count() == 0

    r = _login(client, OWNER)
    assert r.status_code == 200
    token = r.get_json()["access_token"]
    locations = client.get("/admin/locations", headers={"Authorization": f"Bearer {token}"})
    assert locations.status_code == 200 and len(locations.get_json()["locations"]) == 1


def test_every_staff_member_can_sign_in_and_has_shifts(app, client, seeded):
    for email in seeded["staff_emails"]:
        r = _login(client, email)
        assert r.status_code == 200, email
    with app.app_context():
        for user in AppUser.query.filter(AppUser.user_email.like("%@example.test")).all():
            assert ShiftAssignment.query.filter_by(user_id=user.user_id).count() > 0, user.user_email


def test_nothing_the_schedule_rules_reject(seeded):
    assert seeded["skipped"] == []


def test_finished_shifts_have_worked_time_and_future_ones_do_not(app, seeded):
    with app.app_context():
        now = datetime.now(timezone.utc)
        assert Shift.query.filter(Shift.end_time < now).count() > 0
        assert TimeEntry.query.count() == seeded["time_entries"] + seeded["on_the_clock"]
        for e in TimeEntry.query.filter(TimeEntry.clock_out.isnot(None)).all():
            assert e.clock_out > e.clock_in and e.total_minutes > 0
            assert e.shift.end_time < now
        # nothing is recorded for work that hasn't started yet
        assert TimeEntry.query.join(Shift, TimeEntry.shift_id == Shift.shift_id) \
            .filter(Shift.start_time > now).count() == 0


def test_people_on_shift_right_now_are_clocked_in_not_shown_as_late(app):
    # Wednesday 12:00 in New York: the opening and mid shifts are under way, the closing is not.
    with app.app_context():
        info = dev_data.seed_demo(OWNER, PASSWORD, today=date(2026, 11, 25),
                                  now=datetime(2026, 11, 25, 17, 0, tzinfo=timezone.utc))
        now = datetime(2026, 11, 25, 17, 0, tzinfo=timezone.utc)
        open_entries = TimeEntry.query.filter(TimeEntry.clock_out.is_(None)).all()
        assert len(open_entries) == info["on_the_clock"] > 0
        for e in open_entries:
            assert e.shift.start_time <= now < e.shift.end_time
        # every shift that has started has an entry for each person; none that hasn't started does
        started = {a.user_id: a.shift_id for a in ShiftAssignment.query.join(Shift).filter(Shift.start_time <= now)}
        assert TimeEntry.query.count() == ShiftAssignment.query.join(Shift).filter(Shift.start_time <= now).count()
        assert TimeEntry.query.join(Shift, TimeEntry.shift_id == Shift.shift_id) \
            .filter(Shift.start_time > now).count() == 0 and started


def test_seed_refuses_a_database_that_already_has_data(app, seeded):
    with app.app_context():
        with pytest.raises(RuntimeError, match="already has data"):
            dev_data.seed_demo("someone.else@example.org", PASSWORD)
        assert Company.query.count() == 1


@pytest.mark.parametrize("email, password", [("not-an-email", PASSWORD), (OWNER, "short")])
def test_seed_validates_before_touching_the_database(app, email, password):
    with app.app_context():
        with pytest.raises(ValueError):
            dev_data.seed_demo(email, password)
        assert Company.query.count() == 0 and AppUser.query.count() == 0


def test_erase_empties_every_table_and_ids_keep_growing(app, seeded):
    with app.app_context():
        old_max = db.session.query(db.func.max(AppUser.user_id)).scalar()
        dev_data.wipe_all()
        for table in db.metadata.sorted_tables:
            assert db.session.execute(db.text(f'SELECT count(*) FROM "{table.name}"')).scalar() == 0
        # a token saved on a phone for an erased account must not match a future account
        info = dev_data.seed_demo(OWNER, PASSWORD)
        assert db.session.query(db.func.min(AppUser.user_id)).scalar() > old_max
        assert info["shifts"] > 0


def test_erase_needs_the_database_name_typed_exactly(app, seeded, monkeypatch):
    with app.app_context():
        name = db.engine.url.database
    for wrong in ("", "yes", "y", name.upper() + "x", " other "):
        assert dev_data.confirm_wipe(name, ask=lambda _p, w=wrong: w) is False
    assert dev_data.confirm_wipe(name, ask=lambda _p: f"  {name} ") is True


def _script_io(monkeypatch, typed, password=PASSWORD):
    answers = iter(typed)
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(answers))
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": password)


def test_reset_with_the_wrong_name_changes_nothing(app, seeded, monkeypatch, capsys):
    _script_io(monkeypatch, ["wrong-name"])
    assert dev_data.main(["reset"]) == 1
    assert "Nothing was changed" in capsys.readouterr().out
    with app.app_context():
        assert Company.query.count() == 1


def test_fresh_erases_then_loads_and_never_prints_the_password(app, seeded, monkeypatch, capsys):
    with app.app_context():
        name = db.engine.url.database
    _script_io(monkeypatch, [name], password="Another-pass-9876")
    assert dev_data.main(["fresh", "--owner-email", "new.owner@example.org"]) == 0
    out = capsys.readouterr().out
    assert "Another-pass-9876" not in out and PASSWORD not in out
    assert "new.owner@example.org" in out
    with app.app_context():
        assert Company.query.count() == 1
        assert AppUser.query.filter_by(user_email=OWNER).count() == 0
        assert AppUser.query.filter_by(user_email="new.owner@example.org").count() == 1


def test_reset_alone_leaves_an_empty_app_to_sign_up_in(app, seeded, monkeypatch):
    with app.app_context():
        name = db.engine.url.database
    _script_io(monkeypatch, [name])
    assert dev_data.main(["reset"]) == 0
    with app.app_context():
        assert Company.query.count() == 0 and AppUser.query.count() == 0


def test_demo_staff_use_a_reserved_domain_that_cannot_be_a_real_mailbox():
    assert all(dev_data.staff_email(s[0]).endswith("@example.test") for s in dev_data.STAFF)


# ── add-store: a second location under the same owner ─────────────────────────
from models import Location  # noqa: E402


def test_add_store_gives_the_owner_two_locations(app, client, seeded):
    with app.app_context():
        info = dev_data.add_store(PASSWORD)
        assert info["skipped"] == [] and info["shifts"] > 0 and info["owners"] == 1
        assert Company.query.count() == 1 and Location.query.count() == 2
        second = Location.query.filter_by(loc_name=dev_data.STORE_2["name"]).one()
        assert second.timezone == "America/Chicago"
        assert Shift.query.filter(Shift.location_id == second.loc_id,
                                  Shift.status != "published").count() == 0
        general = Channel.query.filter_by(location_id=second.loc_id, channel_type="general").one()
        # owner + new staff + the floater
        assert len(general.members) == 1 + len(dev_data.STAFF_2) + 1

    token = _login(client, OWNER).get_json()["access_token"]
    locs = client.get("/admin/locations", headers={"Authorization": f"Bearer {token}"}).get_json()
    assert sorted(l["name"] for l in locs["locations"]) == [
        "Demo Cafe - Harbour Road", "Demo Cafe - Main Street"]
    # the owner can manage the schedule of the new store, not only see it
    r = client.get(f"/shifts/week-status?location_id={second.loc_id}&week_start={info['weeks'][1]}",
                   headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200


def test_new_store_staff_see_only_their_store(app, client, seeded):
    with app.app_context():
        dev_data.add_store(PASSWORD)
    token = _login(client, dev_data.staff_email("Quinn Foster")).get_json()["access_token"]
    locs = client.get("/admin/locations", headers={"Authorization": f"Bearer {token}"}).get_json()
    assert [l["name"] for l in locs["locations"]] == ["Demo Cafe - Harbour Road"]


def test_the_floater_works_both_stores_without_overlaps(app, seeded):
    with app.app_context():
        info = dev_data.add_store(PASSWORD)
        assert info["floater"] == dev_data.staff_email("Riley Chen")
        riley = AppUser.query.filter_by(user_email=info["floater"]).one()
        locs = {e.location_id for e in riley.employments if e.status == "active"}
        assert len(locs) == 2
        mine = sorted((a.shift.start_time, a.shift.end_time)
                      for a in ShiftAssignment.query.filter_by(user_id=riley.user_id))
        assert all(prev_end <= start for (_s, prev_end), (start, _e) in zip(mine, mine[1:]))
        assert {a.shift.location_id for a in ShiftAssignment.query.filter_by(user_id=riley.user_id)} == locs


def test_add_store_twice_adds_nothing_the_second_time(app, seeded):
    with app.app_context():
        dev_data.add_store(PASSWORD)
        counts = (Location.query.count(), AppUser.query.count(), Shift.query.count())
        with pytest.raises(RuntimeError, match="already exists"):
            dev_data.add_store(PASSWORD)
        assert (Location.query.count(), AppUser.query.count(), Shift.query.count()) == counts


def test_add_store_needs_exactly_one_company(app):
    with app.app_context():
        with pytest.raises(RuntimeError, match="exactly one company"):
            dev_data.add_store(PASSWORD)
        assert Location.query.count() == 0


def test_add_store_command_never_prints_the_password(app, seeded, monkeypatch, capsys):
    _script_io(monkeypatch, [], password="Store-two-pass-55")
    assert dev_data.main(["add-store"]) == 0
    out = capsys.readouterr().out
    assert "Store-two-pass-55" not in out and "Harbour Road" in out
