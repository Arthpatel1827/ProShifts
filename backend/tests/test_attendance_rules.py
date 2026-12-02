"""Attendance rules (Workforce Rules Engine, milestone 3): store windows, late arrivals, missed
punches, no-shows, auto punch-out, rounding into separate payable times, eating-period reminders,
exception review and permissions. sweep() is what Celery beat runs every minute."""
from datetime import datetime, timedelta, timezone

import pytest

from extensions import db
from models import (AttendanceException, Employment, Notification, Role, TimeEntry, TimeEntryAudit)
from services.attendance_service import AttendanceService, round_to
from services.time_entry_service import TimeEntryService

UTC = timezone.utc


def now():
    return datetime.now(UTC).replace(microsecond=0)


def set_policy(client, world, **fields):
    res = client.put("/compliance/policy", json={"location_id": world.loc_a, **fields},
                     headers=world.headers(world.manager_a))
    assert res.status_code == 200, res.get_json()
    return res.get_json()


def kinds(app, user_id):
    with app.app_context():
        return sorted(e.kind for e in AttendanceException.query.filter_by(user_id=user_id).all())


def notes_for(app, user_id, notif_type="attendance"):
    with app.app_context():
        return [n.title for n in Notification.query.filter_by(user_id=user_id, notif_type=notif_type).all()]


def sweep(app, at=None):
    with app.app_context():
        return AttendanceService().sweep(at)


def clock_in(app, user_id, shift_id):
    with app.app_context():
        e = TimeEntryService().clock_in(user_id=user_id, shift_id=shift_id, latitude=0.0, longitude=0.0)
        return e.entry_id


# ── Policy ─────────────────────────────────────────────────────────────────────

def test_attendance_settings_default_validate_and_save(client, world):
    got = client.get(f"/compliance/policy?location_id={world.loc_a}", headers=world.headers(world.manager_a)).get_json()
    assert got["attendance"]["early_clock_in_minutes"] == 15 and got["attendance"]["auto_punch_out_minutes"] is None
    saved = set_policy(client, world, early_clock_in_minutes=30, auto_punch_out_minutes=60, rounding_minutes=15)
    assert saved["attendance"]["early_clock_in_minutes"] == 30 and saved["attendance"]["auto_punch_out_minutes"] == 60
    assert "all hours worked" in saved["rounding_note"]
    for bad in ({"rounding_minutes": 7}, {"late_grace_minutes": 90}, {"auto_punch_out_minutes": 5},
                {"early_clock_in_minutes": "soon"}):
        r = client.put("/compliance/policy", json={"location_id": world.loc_a, **bad}, headers=world.headers(world.manager_a))
        assert r.status_code == 400


# ── Clock-in windows and late arrivals ─────────────────────────────────────────

def test_clock_in_window_comes_from_the_store_policy(app, client, world):
    sid = world.shift(world.loc_a, now() + timedelta(minutes=25), hours=4, assign=[world.staff_a], status="published")
    with app.app_context():
        with pytest.raises(ValueError, match="Too early"):
            TimeEntryService().clock_in(user_id=world.staff_a, shift_id=sid, latitude=0.0, longitude=0.0)
    set_policy(client, world, early_clock_in_minutes=30)
    eid = clock_in(app, world.staff_a, sid)
    with app.app_context():
        assert TimeEntry.query.get(eid).clock_in_source == "employee"
    assert kinds(app, world.staff_a) == []


def test_late_arrival_recorded_once_and_managers_told(app, client, world):
    set_policy(client, world, late_clock_in_minutes=60, late_grace_minutes=5)
    sid = world.shift(world.loc_a, now() - timedelta(minutes=20), hours=4, assign=[world.staff_a], status="published")
    clock_in(app, world.staff_a, sid)
    assert kinds(app, world.staff_a) == ["late_arrival"]
    with app.app_context():
        late = AttendanceException.query.filter_by(kind="late_arrival").one()
        assert 19 <= late.minutes <= 21 and late.severity == "warning"
    assert notes_for(app, world.manager_a) == ["Late arrival"]
    assert notes_for(app, world.staff_a) == []


def test_unscheduled_punch_is_noted(app, world):
    with app.app_context():
        TimeEntryService().clock_in(user_id=world.staff_a, latitude=0.0, longitude=0.0)
    assert kinds(app, world.staff_a) == ["unscheduled_punch"]


# ── The sweep: missed clock-in, no-show ────────────────────────────────────────

def test_missed_clock_in_then_no_show_each_once(app, world):
    start = now() - timedelta(minutes=20)
    sid = world.shift(world.loc_a, start, hours=4, assign=[world.staff_a], status="published")
    world.shift(world.loc_a, start, hours=4, assign=[world.staff_a2], status="draft")      # drafts don't count
    assert sweep(app) == [("missed_clock_in", world.staff_a)]
    assert sweep(app) == []                                                                   # idempotent
    assert notes_for(app, world.manager_a) == ["Hasn't clocked in"]
    assert notes_for(app, world.staff_a) == ["You haven't clocked in"]
    assert sweep(app, start + timedelta(hours=4, minutes=1)) == [("no_show", world.staff_a)]
    assert kinds(app, world.staff_a) == ["missed_clock_in", "no_show"]
    assert kinds(app, world.staff_a2) == []
    with app.app_context():
        assert AttendanceException.query.filter_by(kind="no_show").one().shift_id == sid


def test_no_missed_clock_in_when_they_punched(app, world):
    sid = world.shift(world.loc_a, now() - timedelta(minutes=10), hours=4, assign=[world.staff_a], status="published")
    clock_in(app, world.staff_a, sid)
    assert sweep(app, now() + timedelta(minutes=30)) == []


# ── Missed clock-out and auto punch-out ────────────────────────────────────────

def open_entry(app, user_id, sid, start):
    with app.app_context():
        e = TimeEntry(user_id=user_id, shift_id=sid, clock_in=start, clock_in_source="employee")
        db.session.add(e)
        db.session.commit()
        return e.entry_id


def test_missed_clock_out_without_auto_punch_out(app, world):
    start = now() - timedelta(hours=6)
    sid = world.shift(world.loc_a, start, hours=4, assign=[world.staff_a], status="published")
    eid = open_entry(app, world.staff_a, sid, start)
    assert ("missed_clock_out", world.staff_a) in sweep(app)
    with app.app_context():
        assert TimeEntry.query.get(eid).clock_out is None                     # never closed silently
    assert "You're still clocked in" in notes_for(app, world.staff_a)


def test_auto_punch_out_closes_at_scheduled_end_marked_and_audited(app, client, world):
    set_policy(client, world, auto_punch_out_minutes=60)
    start = now() - timedelta(hours=6)
    sid = world.shift(world.loc_a, start, hours=4, assign=[world.staff_a], status="published")
    eid = open_entry(app, world.staff_a, sid, start)
    sweep(app)
    with app.app_context():
        e = TimeEntry.query.get(eid)
        assert e.clock_out == start + timedelta(hours=4) and e.clock_in == start
        assert e.clock_out_source == "system" and e.auto_punched_out is True and e.total_minutes == 240
        audit = TimeEntryAudit.query.filter_by(entry_id=eid, action="auto_punch_out").one()
        assert audit.changed_by is None and "scheduled end" in audit.reason
    assert kinds(app, world.staff_a) == ["auto_punch_out", "missed_clock_out"]
    assert "Clocked out automatically" in notes_for(app, world.manager_a)
    assert sweep(app) == []


# ── Rounding keeps the real punches ────────────────────────────────────────────

def test_round_to_nearest_step():
    t = lambda h, m, s=0: datetime(2026, 11, 2, h, m, s, tzinfo=UTC)  # noqa: E731
    assert round_to(t(9, 7), 15) == t(9, 0)
    assert round_to(t(9, 7, 30), 15) == t(9, 15)
    assert round_to(t(17, 8), 15) == t(17, 15)
    assert round_to(t(17, 8), 0) == t(17, 8)


def test_rounding_writes_payable_times_and_keeps_actual(app, client, world):
    set_policy(client, world, rounding_minutes=15)
    start = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
    sid = world.shift(world.loc_a, start, hours=8, assign=[world.staff_a], status="published")
    with app.app_context():
        e = TimeEntry(user_id=world.staff_a, shift_id=sid, clock_in=start + timedelta(minutes=7),
                      clock_out=start + timedelta(hours=8, minutes=8), total_minutes=481)
        db.session.add(e)
        db.session.commit()
        AttendanceService().after_clock_out(e)
        e = TimeEntry.query.get(e.entry_id)
        assert e.clock_in == start + timedelta(minutes=7) and e.clock_out == start + timedelta(hours=8, minutes=8)
        assert e.payable_clock_in == start and e.payable_clock_out == start + timedelta(hours=8, minutes=15)
        assert TimeEntryAudit.query.filter(TimeEntryAudit.entry_id == e.entry_id,
                                           TimeEntryAudit.action.like("payable_%")).count() == 2


# ── Eating periods ─────────────────────────────────────────────────────────────

def test_eating_period_reminder_then_missed_break(app, world):
    start = now() - timedelta(hours=4, minutes=40)
    sid = world.shift(world.loc_a, start, hours=8, assign=[world.staff_a], status="published")
    open_entry(app, world.staff_a, sid, start)
    assert ("break_reminder", world.staff_a) in sweep(app)
    assert sweep(app) == []
    assert notes_for(app, world.staff_a, "break_reminder") == ["Eating period coming up"]
    assert ("missed_break", world.staff_a) in sweep(app, now() + timedelta(minutes=25))
    assert "missed_break" in kinds(app, world.staff_a)


def test_break_type_is_recorded(app, world):
    sid = world.shift(world.loc_a, now() - timedelta(minutes=5), hours=8, assign=[world.staff_a], status="published")
    clock_in(app, world.staff_a, sid)
    with app.app_context():
        b = TimeEntryService().start_break(user_id=world.staff_a, kind="rest")
        assert b.kind == "rest" and b.paid is True
        with pytest.raises(ValueError):
            TimeEntryService().start_break(user_id=world.staff_a, kind="nap")


# ── Overtime alerts ────────────────────────────────────────────────────────────

def test_overtime_recorded_once_per_week(app, world):
    with app.app_context():
        monday = datetime(2026, 11, 2, 8, tzinfo=UTC)
        for d in range(5):
            db.session.add(TimeEntry(user_id=world.staff_a, clock_in=monday + timedelta(days=d),
                                     clock_out=monday + timedelta(days=d, hours=10), total_minutes=600))
        db.session.commit()
        svc = AttendanceService()
        svc._overtime_check(world.staff_a, world.loc_a, monday.date(), projected=False)
        svc._overtime_check(world.staff_a, world.loc_a, monday.date(), projected=False)
        rows = AttendanceException.query.filter_by(kind="overtime").all()
        assert len(rows) == 1 and rows[0].details["overtime_hours"] == 6.0


# ── Review and permissions ─────────────────────────────────────────────────────

def test_review_exceptions_permissions_and_history(app, client, world):
    sid = world.shift(world.loc_a, now() - timedelta(minutes=20), hours=4, assign=[world.staff_a], status="published")
    sweep(app)
    with app.app_context():
        xid = AttendanceException.query.filter_by(kind="missed_clock_in").one().exception_id
    lst = client.get(f"/compliance/exceptions?location_id={world.loc_a}&status=open",
                     headers=world.headers(world.manager_a)).get_json()["exceptions"]
    assert [x["exception_id"] for x in lst] == [xid] and lst[0]["name"] == "Sam Staff"
    assert client.get(f"/compliance/exceptions?location_id={world.loc_a}",
                      headers=world.headers(world.staff_a)).status_code == 403
    own = client.get(f"/compliance/exceptions?location_id={world.loc_a}&user_id={world.staff_a}",
                     headers=world.headers(world.staff_a))
    assert own.status_code == 200 and len(own.get_json()["exceptions"]) == 1
    assert len(client.get("/compliance/exceptions/mine", headers=world.headers(world.staff_a)).get_json()["exceptions"]) == 1
    assert client.get(f"/compliance/exceptions?location_id={world.loc_a}",
                      headers=world.headers(world.owner_b)).status_code == 403

    url = f"/compliance/exceptions/{xid}/status"
    assert client.post(url, json={"status": "resolved", "note": "ok"}, headers=world.headers(world.staff_a)).status_code == 403
    assert client.post(url, json={"status": "resolved", "note": "x"}, headers=world.headers(world.owner_b)).status_code == 403
    assert client.post(url, json={"status": "resolved"}, headers=world.headers(world.manager_a)).status_code == 400
    assert client.post(url, json={"status": "acknowledged"}, headers=world.headers(world.manager_a)).status_code == 200
    done = client.post(url, json={"status": "resolved", "note": "Called in sick, shift covered"},
                       headers=world.headers(world.manager_a)).get_json()
    assert done["status"] == "resolved" and done["resolution_note"] == "Called in sick, shift covered"
    assert [h["to"] for h in done["history"]] == ["acknowledged", "resolved"]
