"""Manager compliance dashboard: who's working, who hasn't arrived, eating periods due, hours
and overtime from real punches, pay periods; permissions."""
from datetime import datetime, timedelta, timezone

from extensions import db
from models import TimeEntry
from services.attendance_service import AttendanceService

UTC = timezone.utc


def now():
    return datetime.now(UTC).replace(microsecond=0)


def test_dashboard_attendance_breaks_hours(app, client, world):
    n = now()
    s1 = world.shift(world.loc_a, n - timedelta(hours=4, minutes=45), hours=8, assign=[world.staff_a], status="published")
    world.shift(world.loc_a, n - timedelta(minutes=30), hours=4, assign=[world.staff_a2], status="published")
    with app.app_context():
        db.session.add(TimeEntry(user_id=world.staff_a, shift_id=s1, clock_in=n - timedelta(hours=4, minutes=45)))
        db.session.commit()
        AttendanceService().sweep()
    res = client.get(f"/compliance/dashboard?location_id={world.loc_a}", headers=world.headers(world.manager_a))
    assert res.status_code == 200, res.get_json()
    body = res.get_json()
    assert [w["user_id"] for w in body["attendance"]["working"]] == [world.staff_a]
    assert [r["user_id"] for r in body["attendance"]["not_clocked_in"]] == [world.staff_a2]
    assert [r["user_id"] for r in body["breaks"]["approaching"]] == [world.staff_a]
    assert body["open_exceptions"].get("missed_clock_in") == 1
    names = {h["name"] for h in body["hours"]}
    assert {"Sam Staff", "Ria Barista", "Max Manager"} <= names and "Olive Owner" not in names
    assert len(body["periods"]) == 2 and body["periods"][1]["current"] is True


def test_dashboard_permissions(client, world):
    assert client.get(f"/compliance/dashboard?location_id={world.loc_a}", headers=world.headers(world.staff_a)).status_code == 403
    assert client.get(f"/compliance/dashboard?location_id={world.loc_a}", headers=world.headers(world.owner_b)).status_code == 403


def test_dashboard_flags_open_entry_past_shift_end_without_sweep(app, client, world):
    """A forgotten clock-out shows live, even before the background sweep has run."""
    n = now()
    s1 = world.shift(world.loc_a, n - timedelta(hours=9), hours=8, assign=[world.staff_a], status="published")
    with app.app_context():
        db.session.add(TimeEntry(user_id=world.staff_a, shift_id=s1, clock_in=n - timedelta(hours=9)))
        db.session.commit()
    body = client.get(f"/compliance/dashboard?location_id={world.loc_a}", headers=world.headers(world.manager_a)).get_json()
    row = next(w for w in body["attendance"]["working"] if w["user_id"] == world.staff_a)
    assert 55 <= row["minutes_past_shift_end"] <= 65   # shift ended an hour ago; 15-minute window passed
    assert body["attendance"]["missed_clock_out"] == []  # no exception written yet: no sweep ran


def test_dashboard_open_entry_within_window_not_flagged(app, client, world):
    n = now()
    s1 = world.shift(world.loc_a, n - timedelta(hours=8, minutes=5), hours=8, assign=[world.staff_a], status="published")
    with app.app_context():
        db.session.add(TimeEntry(user_id=world.staff_a, shift_id=s1, clock_in=n - timedelta(hours=8, minutes=5)))
        db.session.commit()
    body = client.get(f"/compliance/dashboard?location_id={world.loc_a}", headers=world.headers(world.manager_a)).get_json()
    row = next(w for w in body["attendance"]["working"] if w["user_id"] == world.staff_a)
    assert row["minutes_past_shift_end"] is None
