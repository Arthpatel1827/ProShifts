"""Publish later and auto-schedule (services/auto_publish_service.py).

Time is frozen through utils.timezones.utc_now; run_due() is what the every-minute beat
task calls.
"""
from datetime import date, datetime, timedelta, timezone

import pytest

from extensions import db
from models import (AutoSchedule, Location, Notification, ScheduledPublish, Shift, ShiftAssignment,
                    ShiftBreak, TimeOffRequest)
from services.auto_publish_service import AutoPublishService
from utils import timezones as tzu

UTC = timezone.utc
W = datetime(2027, 3, 1, tzinfo=UTC)          # a Monday: "this week"
NEXT = W + timedelta(days=7)                   # the week auto-schedule publishes
THU_5PM = W + timedelta(days=3, hours=17)      # weekday 3, "17:00"


@pytest.fixture
def clock(monkeypatch):
    state = {"now": W}
    monkeypatch.setattr(tzu, "utc_now", lambda: state["now"])

    def set_(moment):
        state["now"] = moment
    return set_


def run(app, now):
    with app.app_context():
        return AutoPublishService().run_due(now=now)


def turn_on(client, world, weekday=3, time="17:00", enabled=True):
    return client.put("/shifts/auto-schedule", json={"location_id": world.loc_a, "enabled": enabled,
                                                     "weekday": weekday, "time": time},
                      headers=world.headers(world.manager_a))


def week_shifts(app, loc_id, monday):
    with app.app_context():
        rows = (Shift.query.filter(Shift.location_id == loc_id, Shift.start_time >= monday,
                                   Shift.start_time < monday + timedelta(days=7))
                .order_by(Shift.start_time).all())
        return [{"start": tzu.as_aware_utc(s.start_time), "status": s.status,
                 "people": sorted(a.user_id for a in s.assignments), "breaks": len(s.breaks)} for s in rows]


def notes(app, user_id, notif_type):
    with app.app_context():
        return [n.body for n in Notification.query.filter_by(user_id=user_id, notif_type=notif_type).all()]


# ── Auto-schedule ────────────────────────────────────────────────────────────

def test_off_by_default_does_nothing(app, client, world, clock):
    world.shift(world.loc_a, W + timedelta(hours=9), assign=[world.staff_a], status="published")
    res = client.get(f"/shifts/auto-schedule?location_id={world.loc_a}", headers=world.headers(world.manager_a))
    assert res.status_code == 200 and res.get_json()["enabled"] is False
    assert run(app, THU_5PM + timedelta(minutes=1)) == []
    assert week_shifts(app, world.loc_a, NEXT) == []


def test_copies_last_week_with_same_people_and_publishes_once(app, client, world, clock):
    world.shift(world.loc_a, W + timedelta(hours=9), assign=[world.staff_a], status="published")
    sid = world.shift(world.loc_a, W + timedelta(days=1, hours=12), hours=6,
                      assign=[world.staff_a2, world.staff_a], status="published")
    with app.app_context():
        db.session.add(ShiftBreak(shift_id=sid, start_time=W + timedelta(days=1, hours=15),
                                  end_time=W + timedelta(days=1, hours=15, minutes=30)))
        db.session.commit()
    body = turn_on(client, world).get_json()
    assert body["enabled"] and body["next_week_start"] == NEXT.date().isoformat()
    assert body["next_run_at"] == THU_5PM.isoformat()

    assert run(app, THU_5PM - timedelta(minutes=1)) == []          # not yet
    out = run(app, THU_5PM)
    assert out[0]["published"] == 2 and out[0]["copied"] == 2 and out[0]["left_off"] == []
    copied = week_shifts(app, world.loc_a, NEXT)
    assert [c["start"] for c in copied] == [NEXT + timedelta(hours=9), NEXT + timedelta(days=1, hours=12)]
    assert [c["people"] for c in copied] == [[world.staff_a], sorted([world.staff_a, world.staff_a2])]
    assert all(c["status"] == "published" for c in copied) and copied[1]["breaks"] == 1

    assert any("now available" in b for b in notes(app, world.staff_a, "schedule_published"))
    summary = notes(app, world.manager_a, "schedule_auto_published")
    assert len(summary) == 1 and "published automatically (2 shifts)" in summary[0]
    assert notes(app, world.staff_a, "schedule_auto_published") == []   # staff get only the usual notice

    assert run(app, THU_5PM + timedelta(minutes=1)) == []           # never twice
    assert len(week_shifts(app, world.loc_a, NEXT)) == 2
    status = client.get(f"/shifts/auto-schedule?location_id={world.loc_a}", headers=world.headers(world.manager_a)).get_json()
    assert status["last_run"]["status"] == "done"
    assert status["next_week_start"] == (NEXT + timedelta(days=7)).date().isoformat()


def test_someone_who_cant_work_is_left_off_and_the_shift_stays_open(app, client, world, clock):
    world.shift(world.loc_a, W + timedelta(days=2, hours=9), assign=[world.staff_a2], status="published")
    with app.app_context():
        day = (NEXT + timedelta(days=2)).date()
        db.session.add(TimeOffRequest(user_id=world.staff_a2, comp_id=world.comp_a, start_date=day,
                                      end_date=day, status="approved"))
        db.session.commit()
    turn_on(client, world)
    out = run(app, THU_5PM)[0]
    assert out["published"] == 1 and len(out["left_off"]) == 1
    assert out["left_off"][0]["name"] == "Ria Barista"
    assert week_shifts(app, world.loc_a, NEXT)[0]["people"] == []     # open shift
    summary = notes(app, world.manager_a, "schedule_auto_published")[0]
    assert "1 left off" in summary and "Ria Barista" in summary


def test_next_week_already_built_is_published_as_is(app, client, world, clock):
    world.shift(world.loc_a, W + timedelta(hours=9), assign=[world.staff_a], status="published")
    world.shift(world.loc_a, NEXT + timedelta(days=4, hours=7), assign=[world.staff_a2])   # a draft
    turn_on(client, world)
    out = run(app, THU_5PM)[0]
    assert out["copied"] == 0 and out["published"] == 1
    nxt = week_shifts(app, world.loc_a, NEXT)
    assert len(nxt) == 1 and nxt[0]["status"] == "published" and nxt[0]["people"] == [world.staff_a2]
    assert "already had shifts" in notes(app, world.manager_a, "schedule_auto_published")[0]


def test_nothing_to_copy_tells_managers(app, client, world, clock):
    turn_on(client, world)
    out = run(app, THU_5PM)[0]
    assert out["published"] == 0
    assert "wasn't published" in notes(app, world.manager_a, "schedule_auto_published")[0]


def test_turning_it_on_after_the_time_waits_for_next_week(app, client, world, clock):
    world.shift(world.loc_a, W + timedelta(hours=9), assign=[world.staff_a], status="published")
    clock(THU_5PM + timedelta(hours=2))
    body = turn_on(client, world).get_json()
    assert body["next_run_at"] == (THU_5PM + timedelta(days=7)).isoformat()
    assert run(app, THU_5PM + timedelta(hours=2, minutes=1)) == []
    assert week_shifts(app, world.loc_a, NEXT) == []


def test_turned_off_stops_it(app, client, world, clock):
    world.shift(world.loc_a, W + timedelta(hours=9), assign=[world.staff_a], status="published")
    turn_on(client, world)
    turn_on(client, world, enabled=False)
    assert run(app, THU_5PM) == []


def test_copy_keeps_local_wall_time_across_dst(app, client, world, clock):
    with app.app_context():
        Location.query.get(world.loc_a).timezone = "America/New_York"
        db.session.commit()
    week = datetime(2026, 10, 26, 4, tzinfo=UTC)                # Mon Oct 26 00:00 EDT
    nine_am_fri = datetime(2026, 10, 30, 13, tzinfo=UTC)         # 9:00 EDT
    world.shift(world.loc_a, nine_am_fri, assign=[world.staff_a], status="published")
    clock(datetime(2026, 10, 26, 12, tzinfo=UTC))
    turn_on(client, world, weekday=3, time="17:00")
    out = run(app, datetime(2026, 10, 29, 21, tzinfo=UTC))[0]     # Thu 17:00 EDT
    assert out["published"] == 1
    copied = week_shifts(app, world.loc_a, week + timedelta(days=7))
    assert copied[0]["start"] == datetime(2026, 11, 6, 14, tzinfo=UTC)   # still 9:00, now EST


def test_settings_validation_and_permissions(client, world, clock):
    h = world.headers(world.manager_a)
    assert client.put("/shifts/auto-schedule", json={"location_id": world.loc_a, "enabled": True, "weekday": 9},
                      headers=h).status_code == 400
    assert client.put("/shifts/auto-schedule", json={"location_id": world.loc_a, "enabled": True, "time": "25:00"},
                      headers=h).status_code == 400
    assert client.put("/shifts/auto-schedule", json={"location_id": world.loc_a, "enabled": True},
                      headers=world.headers(world.staff_a)).status_code == 403
    assert client.get(f"/shifts/auto-schedule?location_id={world.loc_a}",
                      headers=world.headers(world.owner_b)).status_code == 403


# ── Publish later ────────────────────────────────────────────────────────────

def schedule(client, world, when, week=NEXT, user=None):
    return client.post("/shifts/scheduled-publish",
                       json={"location_id": world.loc_a, "week_start": week.date().isoformat(), "publish_at": when},
                       headers=world.headers(user or world.manager_a))


def test_publish_later_publishes_at_the_chosen_time(app, client, world, clock):
    world.shift(world.loc_a, NEXT + timedelta(hours=9), assign=[world.staff_a])
    res = schedule(client, world, "2027-03-05T08:30")
    assert res.status_code == 201, res.get_json()
    body = res.get_json()
    assert body["status"] == "pending" and body["publish_at"] == "2027-03-05T08:30:00+00:00"
    listed = client.get(f"/shifts/scheduled-publish?location_id={world.loc_a}",
                        headers=world.headers(world.manager_a)).get_json()["scheduled"]
    assert [x["publish_id"] for x in listed] == [body["publish_id"]]

    at = datetime(2027, 3, 5, 8, 30, tzinfo=UTC)
    assert run(app, at - timedelta(minutes=1)) == []
    assert week_shifts(app, world.loc_a, NEXT)[0]["status"] == "draft"
    out = run(app, at)
    assert out == [{"publish_id": body["publish_id"], "status": "done", "published": 1}]
    assert week_shifts(app, world.loc_a, NEXT)[0]["status"] == "published"
    assert any("now available" in b for b in notes(app, world.staff_a, "schedule_published"))
    assert "published as planned" in notes(app, world.manager_a, "schedule_auto_published")[0]
    assert run(app, at + timedelta(minutes=1)) == []


def test_publish_later_store_time_and_rescheduling(app, client, world, clock):
    with app.app_context():
        Location.query.get(world.loc_a).timezone = "America/Chicago"
        db.session.commit()
    world.shift(world.loc_a, NEXT + timedelta(hours=15), assign=[world.staff_a])
    first = schedule(client, world, "2027-03-05T08:30").get_json()
    assert first["publish_at"] == "2027-03-05T14:30:00+00:00"        # 8:30 AM Chicago
    second = schedule(client, world, "2027-03-06T09:00").get_json()
    assert second["publish_id"] == first["publish_id"]                 # moved, not duplicated
    with app.app_context():
        assert ScheduledPublish.query.filter_by(status="pending").count() == 1


def test_publish_later_validation(app, client, world, clock):
    assert schedule(client, world, "2027-03-05T08:30").status_code == 400      # no drafts that week
    world.shift(world.loc_a, NEXT + timedelta(hours=9), assign=[world.staff_a])
    assert schedule(client, world, "2027-02-01T08:30").status_code == 400      # in the past
    assert schedule(client, world, "soon").status_code == 400
    assert schedule(client, world, "2027-03-05T08:30", user=world.staff_a).status_code == 403
    assert schedule(client, world, "2027-03-05T08:30", user=world.owner_b).status_code == 403


def test_cancel_publish_later(app, client, world, clock):
    world.shift(world.loc_a, NEXT + timedelta(hours=9), assign=[world.staff_a])
    pid = schedule(client, world, "2027-03-05T08:30").get_json()["publish_id"]
    assert client.delete(f"/shifts/scheduled-publish/{pid}", headers=world.headers(world.staff_a)).status_code == 403
    res = client.delete(f"/shifts/scheduled-publish/{pid}", headers=world.headers(world.manager_a))
    assert res.status_code == 200 and res.get_json()["status"] == "cancelled"
    assert run(app, datetime(2027, 3, 6, tzinfo=UTC)) == []
    assert week_shifts(app, world.loc_a, NEXT)[0]["status"] == "draft"
    assert client.delete(f"/shifts/scheduled-publish/{pid}", headers=world.headers(world.manager_a)).status_code == 400


def test_published_by_hand_before_the_time_is_quiet(app, client, world, clock):
    world.shift(world.loc_a, NEXT + timedelta(hours=9), assign=[world.staff_a])
    schedule(client, world, "2027-03-05T08:30")
    assert client.post("/shifts/publish", json={"location_id": world.loc_a, "week_start": NEXT.date().isoformat()},
                       headers=world.headers(world.manager_a)).status_code == 200
    out = run(app, datetime(2027, 3, 5, 8, 30, tzinfo=UTC))
    assert out[0]["status"] == "done" and out[0]["published"] == 0
    assert notes(app, world.manager_a, "schedule_auto_published") == []


def test_managers_own_publish_later_wins_over_auto(app, client, world, clock):
    world.shift(world.loc_a, W + timedelta(hours=9), assign=[world.staff_a], status="published")
    world.shift(world.loc_a, NEXT + timedelta(hours=10), assign=[world.staff_a2])
    turn_on(client, world)
    schedule(client, world, "2027-03-06T12:00")                        # after auto's Thursday 5 PM
    assert run(app, THU_5PM) == []
    assert week_shifts(app, world.loc_a, NEXT)[0]["status"] == "draft"
    out = run(app, datetime(2027, 3, 6, 12, tzinfo=UTC))
    assert out[0]["published"] == 1 and len(week_shifts(app, world.loc_a, NEXT)) == 1
