"""Pay periods and timesheet closing (Workforce Rules Engine, milestone 4): periods from store
settings, timesheets from real time, approval snapshots, closing locks corrections, owner-only
reopen with a reason, CSV export from approved numbers, reminders, permissions."""
import csv
import io
from datetime import date, datetime, timedelta, timezone

import pytest

from extensions import db
from models import AppUser, BreakEntry, Notification, PayPeriod, TimeEntry
from services.pay_period_service import PayPeriodService
from services.time_entry_service import TimeEntryService

UTC = timezone.utc
MON = date(2026, 11, 2)


@pytest.fixture
def weekly(client, world):
    res = client.put("/compliance/policy", json={"location_id": world.loc_a, "pay_frequency": "weekly",
                                                 "pay_period_anchor": "2026-11-02"},
                     headers=world.headers(world.manager_a))
    assert res.status_code == 200, res.get_json()
    return world


def add_entry(app, user_id, d, h1, h2, meal_at=None, open_=False):
    with app.app_context():
        start = datetime(d.year, d.month, d.day, h1, tzinfo=UTC)
        t = TimeEntry(user_id=user_id, clock_in=start,
                      clock_out=None if open_ else datetime(d.year, d.month, d.day, h2, tzinfo=UTC),
                      total_minutes=None if open_ else (h2 - h1) * 60)
        db.session.add(t)
        db.session.flush()
        if meal_at is not None:
            bs = datetime(d.year, d.month, d.day, meal_at, tzinfo=UTC)
            db.session.add(BreakEntry(entry_id=t.entry_id, break_start=bs, break_end=bs + timedelta(minutes=30),
                                      duration_minutes=30, kind="eating", paid=False))
        db.session.commit()
        return t.entry_id


def ten_hour_week(app, user_id):
    return [add_entry(app, user_id, MON + timedelta(days=i), 8, 18, meal_at=13) for i in range(5)]


def period_id(app, world, day=MON):
    with app.app_context():
        return PayPeriodService().period_for(world.loc_a, day).period_id


def post(client, world, user, path, **body):
    return client.post(f"/compliance/pay-periods/{path}", json=body, headers=world.headers(user))


def test_settings_validated_and_periods_listed(client, weekly):
    w = weekly
    assert client.put("/compliance/policy", json={"location_id": w.loc_a, "pay_frequency": "monthly"},
                      headers=w.headers(w.manager_a)).status_code == 400
    body = client.get(f"/compliance/pay-periods?location_id={w.loc_a}", headers=w.headers(w.manager_a)).get_json()
    assert body["pay_frequency"] == "weekly" and len(body["periods"]) == 6
    starts = [date.fromisoformat(p["start_date"]) for p in body["periods"]]
    assert all((s - MON).days % 7 == 0 for s in starts) and body["periods"][0]["current"] is True
    assert client.get(f"/compliance/pay-periods?location_id={w.loc_a}", headers=w.headers(w.staff_a)).status_code == 403
    assert client.get(f"/compliance/pay-periods?location_id={w.loc_a}", headers=w.headers(w.owner_b)).status_code == 403


def test_biweekly_default_period_is_14_days(app, world):
    with app.app_context():
        start, end = PayPeriodService().bounds_for(world.loc_a, MON)
        assert (end - start).days == 13 and start.weekday() == 0


def test_timesheet_from_real_time(app, client, weekly):
    w = weekly
    ten_hour_week(app, w.staff_a)
    pid = period_id(app, w)
    body = client.get(f"/compliance/pay-periods/{pid}", headers=w.headers(w.manager_a)).get_json()
    sheet = next(s for s in body["timesheets"] if s["user_id"] == w.staff_a)
    assert sheet["worked_hours"] == 47.5 and sheet["overtime_hours"] == 3.5 and sheet["regular_hours"] == 44.0
    assert sheet["unpaid_eating_minutes"] == 150 and len(sheet["entries"]) == 5 and sheet["approved"] is False
    assert sheet["rulesets"] == ["CA-ON 2026-10-01"]
    assert sheet["unresolved_compliance"] == 5                   # 5 days over 8 hours, no agreement
    assert body["summary"]["awaiting_approval"] == 1


def test_approve_close_lock_export_reopen(app, client, weekly):
    w = weekly
    ids = ten_hour_week(app, w.staff_a)
    add_entry(app, w.staff_a2, MON, 9, 13)
    pid = period_id(app, w)
    assert post(client, w, w.staff_a, f"{pid}/approve", user_id=w.staff_a).status_code == 403
    assert post(client, w, w.owner_b, f"{pid}/approve", user_id=w.staff_a).status_code == 403
    ok = post(client, w, w.manager_a, f"{pid}/approve", user_id=w.staff_a)
    assert ok.status_code == 200 and ok.get_json()["approved"] is True
    assert post(client, w, w.manager_a, f"{pid}/approve", user_id=w.staff_a).status_code == 400

    # everyone must be approved before closing
    blocked = post(client, w, w.manager_a, f"{pid}/close")
    assert blocked.status_code == 400 and "Ria Barista" in blocked.get_json()["error"]
    assert client.get(f"/compliance/pay-periods/{pid}/export.csv", headers=w.headers(w.manager_a)).status_code == 400
    post(client, w, w.manager_a, f"{pid}/approve", user_id=w.staff_a2)
    closed = post(client, w, w.manager_a, f"{pid}/close")
    assert closed.status_code == 200 and closed.get_json()["status"] == "closed"

    # closed: no corrections, no approvals
    with app.app_context():
        with pytest.raises(ValueError, match="closed pay period"):
            TimeEntryService().correct_entry(manager_user_id=w.manager_a, entry_id=ids[0], reason="typo",
                                             clock_out="2026-11-02T17:00")
    assert post(client, w, w.manager_a, f"{pid}/unapprove", user_id=w.staff_a).status_code == 400

    # export reads the approved snapshot
    with app.app_context():
        AppUser.query.get(w.staff_a2).display_name = "=HYPERLINK(1)"
        db.session.commit()
    res = client.get(f"/compliance/pay-periods/{pid}/export.csv", headers=w.headers(w.manager_a))
    assert res.status_code == 200 and res.mimetype == "text/csv"
    rows = list(csv.DictReader(io.StringIO(res.get_data(as_text=True))))
    sam = next(r for r in rows if r["employee_id"] == str(w.staff_a))
    assert (sam["regular_hours"], sam["overtime_hours"], sam["payable_hours"]) == ("44.0", "3.5", "47.5")
    assert sam["store"] == "Downtown" and sam["period_start"] == "2026-11-02" and sam["period_end"] == "2026-11-08"
    assert next(r for r in rows if r["employee_id"] == str(w.staff_a2))["name"] == "Ria Barista"   # snapshot, not today's name
    assert client.get(f"/compliance/pay-periods/{pid}/export.csv", headers=w.headers(w.staff_a)).status_code == 403

    # reopen: owners only, with a reason; history kept; corrections work again
    assert post(client, w, w.manager_a, f"{pid}/reopen", reason="missed tip").status_code == 403
    assert post(client, w, w.owner_a, f"{pid}/reopen").status_code == 400
    reopened = post(client, w, w.owner_a, f"{pid}/reopen", reason="Late correction from Sam")
    assert reopened.status_code == 200
    assert [h["action"] for h in reopened.get_json()["history"]] == ["closed", "reopened"]
    with app.app_context():
        TimeEntryService().correct_entry(manager_user_id=w.manager_a, entry_id=ids[0], reason="left at 5",
                                         clock_out="2026-11-02T17:00")


def test_missing_punch_blocks_approval(app, client, weekly):
    w = weekly
    add_entry(app, w.staff_a, MON, 9, None, open_=True)
    pid = period_id(app, w)
    sheet = client.get(f"/compliance/pay-periods/{pid}/timesheets/{w.staff_a}",
                       headers=w.headers(w.manager_a)).get_json()["timesheet"]
    assert len(sheet["missing_punches"]) == 1
    res = post(client, w, w.manager_a, f"{pid}/approve", user_id=w.staff_a)
    assert res.status_code == 400 and "no clock-out" in res.get_json()["error"]


def test_current_period_cannot_close(app, client, weekly):
    w = weekly
    with app.app_context():
        pid = PayPeriodService().period_for(w.loc_a, datetime.now(UTC).date()).period_id
    res = post(client, w, w.manager_a, f"{pid}/close")
    assert res.status_code == 400 and "after its last day" in res.get_json()["error"]


def test_employees_see_only_their_own_timesheet(app, client, weekly):
    w = weekly
    ten_hour_week(app, w.staff_a)
    pid = period_id(app, w)
    own = client.get(f"/compliance/pay-periods/{pid}/timesheets/{w.staff_a}", headers=w.headers(w.staff_a))
    assert own.status_code == 200 and own.get_json()["timesheet"]["worked_hours"] == 47.5
    assert client.get(f"/compliance/pay-periods/{pid}/timesheets/{w.staff_a2}",
                      headers=w.headers(w.staff_a)).status_code == 403
    assert client.get(f"/compliance/pay-periods/{pid}", headers=w.headers(w.staff_a)).status_code == 403
    assert client.get(f"/compliance/pay-periods/{pid}/timesheets/{w.staff_a}",
                      headers=w.headers(w.owner_b)).status_code == 403
    mine = client.get("/compliance/my-timesheet?date=2026-11-04", headers=w.headers(w.staff_a)).get_json()
    assert mine["period"]["start_date"] == "2026-11-02" and mine["timesheet"]["overtime_hours"] == 3.5


def test_reminders_once_per_period(app, weekly):
    w = weekly
    pid = period_id(app, w)
    with app.app_context():
        svc = PayPeriodService()
        assert svc.reminders(datetime(2026, 11, 8, 12, tzinfo=UTC)) == [("closing_notified", pid)]
        assert svc.reminders(datetime(2026, 11, 8, 13, tzinfo=UTC)) == []
        assert svc.reminders(datetime(2026, 11, 9, 12, tzinfo=UTC)) == [("ended_notified", pid)]
        assert svc.reminders(datetime(2026, 11, 9, 13, tzinfo=UTC)) == []
        titles = [n.title for n in Notification.query.filter_by(user_id=w.manager_a, notif_type="pay_period").all()]
        assert titles == ["Pay period ends today", "Timesheets to approve"]
        assert Notification.query.filter_by(user_id=w.staff_a, notif_type="pay_period").count() == 0
        assert PayPeriod.query.get(pid).status == "open"


def test_no_reminder_flood_for_old_periods(app, weekly):
    """First sweep after install: a period that ended weeks ago is marked, not announced."""
    w = weekly
    pid = period_id(app, w)
    with app.app_context():
        svc = PayPeriodService()
        assert svc.reminders(datetime(2026, 11, 30, 12, tzinfo=UTC)) == []
        assert svc.reminders(datetime(2026, 11, 30, 13, tzinfo=UTC)) == []
        assert Notification.query.filter_by(user_id=w.manager_a, notif_type="pay_period").count() == 0
        hist = PayPeriod.query.get(pid).history
        assert any(h.get("action") == "ended_notified" and h.get("skipped") for h in hist)
