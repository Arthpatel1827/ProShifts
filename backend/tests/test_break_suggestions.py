""""Breaks next" on the manager dashboard (services/break_suggestion_service.py)."""
from datetime import datetime, timedelta, timezone

from extensions import db
from models import BreakEntry, ShiftBreak, TimeEntry

NOW = lambda: datetime.now(timezone.utc).replace(microsecond=0)


def _on_clock(app, world, uid, started_ago_h, shift_hours=10, breaks=(), planned=()):
    start = NOW() - timedelta(hours=started_ago_h)
    sid = world.shift(world.loc_a, start, hours=shift_hours, assign=[uid], status="published")
    with app.app_context():
        for p_start in planned:
            db.session.add(ShiftBreak(shift_id=sid, start_time=p_start, end_time=p_start + timedelta(minutes=30)))
        e = TimeEntry(user_id=uid, shift_id=sid, clock_in=start)
        db.session.add(e)
        db.session.flush()
        for b_start, b_end in breaks:
            db.session.add(BreakEntry(entry_id=e.entry_id, break_start=b_start, break_end=b_end,
                                      duration_minutes=int((b_end - b_start).total_seconds() // 60) if b_end else None))
        db.session.commit()
    return sid


def _get(client, world, who=None):
    r = client.get(f"/admin/analytics/breaks?location_id={world.loc_a}", headers=world.headers(who or world.manager_a))
    assert r.status_code == 200, r.get_json()
    return r.get_json()["people"]


def test_order_overdue_then_due_soon_then_on_break(app, client, world):
    _on_clock(app, world, world.staff_a, started_ago_h=6)                    # 6h, no break → overdue
    _on_clock(app, world, world.manager_a, started_ago_h=4.75)               # due in 15 min
    _on_clock(app, world, world.owner_a, started_ago_h=3,
              breaks=[(NOW() - timedelta(minutes=10), None)])                 # on break now
    people = _get(client, world)
    assert [(p["user_id"], p["status"]) for p in people] == [
        (world.staff_a, "overdue"), (world.manager_a, "due_soon"), (world.owner_a, "on_break")]
    assert "no break yet" in people[0]["reason"] and people[0]["minutes"] < 0
    assert people[2]["due_at"]   # back at


def test_a_scheduled_break_sets_the_time(app, client, world):
    planned = NOW() + timedelta(hours=2)
    _on_clock(app, world, world.staff_a, started_ago_h=1, planned=[planned])
    p = _get(client, world)[0]
    assert p["status"] == "later" and p["reason"].startswith("Scheduled break") and 115 <= p["minutes"] <= 120


def test_the_clock_restarts_after_a_break_and_short_shifts_need_none(app, client, world):
    back = NOW() - timedelta(hours=1)
    _on_clock(app, world, world.staff_a, started_ago_h=5, breaks=[(back - timedelta(minutes=30), back)])
    _on_clock(app, world, world.manager_a, started_ago_h=1, shift_hours=4)      # 4h shift: none due
    people = _get(client, world)
    assert [p["user_id"] for p in people] == [world.staff_a]
    assert people[0]["status"] == "later" and "since their last break" in people[0]["reason"]


def test_only_managers_of_this_store(client, world):
    r = client.get(f"/admin/analytics/breaks?location_id={world.loc_a}", headers=world.headers(world.staff_a))
    assert r.status_code == 403
    r = client.get(f"/admin/analytics/breaks?location_id={world.loc_b}", headers=world.headers(world.manager_a))
    assert r.status_code == 403
