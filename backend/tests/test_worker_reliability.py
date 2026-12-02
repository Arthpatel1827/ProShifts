"""Pilot QA, phase 6: the every-minute jobs under real-world conditions: overlapping runs, Redis
down, worker restarts, a heartbeat for the Docker healthcheck, and both beat jobs together."""
import os
from datetime import datetime, timedelta, timezone

import pytest

import extensions
from extensions import db
from models import AttendanceException, BreakEntry, Notification, TimeEntry
from services.attendance_service import AttendanceService
from workers import tasks

UTC = timezone.utc


class FakeRedis:
    def __init__(self, fail=False):
        self.store, self.fail = {}, fail

    def set(self, key, value, nx=False, ex=None):
        if self.fail:
            raise ConnectionError("redis down")
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    def delete(self, key):
        if self.fail:
            raise ConnectionError("redis down")
        self.store.pop(key, None)


@pytest.fixture
def heartbeat(tmp_path, monkeypatch):
    path = tmp_path / "hb"
    monkeypatch.setattr(tasks, "HEARTBEAT_FILE", str(path))
    return path


def test_sweep_writes_heartbeat_and_releases_lock(app, heartbeat, monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(extensions, "redis_client", fake)
    with app.app_context():
        assert tasks.run_attendance_sweep.run() == []
    assert heartbeat.exists() and tasks.SWEEP_LOCK not in fake.store


def test_overlapping_sweep_is_skipped(app, heartbeat, monkeypatch):
    fake = FakeRedis()
    fake.store[tasks.SWEEP_LOCK] = "1"                 # a previous sweep is still running
    monkeypatch.setattr(extensions, "redis_client", fake)
    called = []
    monkeypatch.setattr(AttendanceService, "sweep", lambda self, now=None: called.append(1) or [])
    with app.app_context():
        assert tasks.run_attendance_sweep.run() == []
    assert called == [] and not heartbeat.exists()


def test_sweep_still_runs_when_redis_lock_is_unavailable(app, heartbeat, monkeypatch):
    monkeypatch.setattr(extensions, "redis_client", FakeRedis(fail=True))
    called = []
    monkeypatch.setattr(AttendanceService, "sweep", lambda self, now=None: called.append(1) or [])
    with app.app_context():
        tasks.run_attendance_sweep.run()
    assert called == [1] and heartbeat.exists()


def test_publishing_and_sweep_run_together(app, heartbeat, monkeypatch):
    monkeypatch.setattr(extensions, "redis_client", FakeRedis())
    with app.app_context():
        tasks.run_scheduled_publishing.run()
        tasks.run_attendance_sweep.run()
        tasks.run_scheduled_publishing.run()
    assert heartbeat.exists()


def test_break_reminder_never_sent_twice_even_if_two_sweeps_race(app, world, monkeypatch):
    """Audit defect: the reminder was sent before its dedupe row was written, so two sweeps
    running at once could both send it. The row is now claimed first."""
    w = world
    now = datetime.now(UTC).replace(microsecond=0)
    s = w.shift(w.loc_a, now - timedelta(hours=4, minutes=40), hours=8, assign=[w.staff_a], status="published")
    import services.attendance_service as att
    real_create = att.notif.create

    def create(**kw):
        if kw.get("notif_type") == "break_reminder":     # the claim must already be saved
            assert AttendanceException.query.filter_by(user_id=w.staff_a, kind="break_reminder").count() == 1
        return real_create(**kw)
    monkeypatch.setattr(att.notif, "create", create)
    with app.app_context():
        e = TimeEntry(user_id=w.staff_a, shift_id=s, clock_in=now - timedelta(hours=4, minutes=40))
        db.session.add(e)
        db.session.commit()
        AttendanceService().sweep(now)
        AttendanceService().sweep(now + timedelta(seconds=30))
        sent = Notification.query.filter_by(user_id=w.staff_a, notif_type="break_reminder").count()
        assert sent == 1
        assert AttendanceException.query.filter_by(user_id=w.staff_a, kind="break_reminder").count() == 1


def test_restart_catches_up_on_what_was_missed(app, world):
    """The sweep keeps no memory between runs: after a worker restart, the first run finds the
    missed clock-in from the minutes it was down, once."""
    w = world
    start = datetime(2026, 11, 10, 14, tzinfo=UTC)
    w.shift(w.loc_a, start, hours=8, assign=[w.staff_a], status="published")
    with app.app_context():
        # the worker was down from start+5 to start+40
        out = AttendanceService().sweep(start + timedelta(minutes=40))
        assert ("missed_clock_in", w.staff_a) in out
        assert AttendanceService().sweep(start + timedelta(minutes=41)) == []


def test_compose_has_worker_healthcheck():
    root = os.path.join(os.path.dirname(__file__), "..", "..", "docker-compose.yml")
    text = open(root).read()
    worker = text[text.index("\n  worker:"):text.index("\n  web:")]
    assert "healthcheck:" in worker and "proshifts-worker-heartbeat" in worker


def test_api_says_briefly_unavailable_when_redis_is_down(app, client, world, monkeypatch):
    """Pilot QA: with Redis down, signed-in requests failed with a bare 500. They are still
    refused (revoked-token checks need Redis) but now with a clear 503."""
    import redis

    def down(*a, **k):
        raise redis.exceptions.ConnectionError("Error 111 connecting to 127.0.0.1:6379")
    monkeypatch.setattr(extensions.redis_client, "exists", down)
    r = client.get("/compliance/me", headers=world.headers(world.staff_a))
    assert r.status_code == 503 and "briefly unavailable" in r.get_json()["error"]
