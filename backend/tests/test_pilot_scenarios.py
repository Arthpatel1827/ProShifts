"""Pilot QA, phase 3: a restaurant's real week, end to end, through the real services and API.

Store A ("Downtown") is in Toronto, store A2 ("Uptown") in Vancouver; both belong to company A.
Fixed dates in the week of Mon 2026-11-09 (after the Nov 1 DST change), so every number is exact.
Scenarios A–H follow the pilot QA plan; each test says what a manager would see.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from extensions import db
from models import (AttendanceException, BreakEntry, Location, Notification, PayPeriod, TimeEntry,
                    TimeEntryAudit, TimesheetApproval)
from rules.engine import evaluate_week
from rules.types import BreakFact, EmployeeFacts, PolicyFacts, WorkFact
from services.attendance_service import AttendanceService
from services.pay_period_service import PayPeriodService
from services.time_entry_service import TimeEntryService

TOR = ZoneInfo("America/Toronto")
VAN = ZoneInfo("America/Vancouver")
UTC = timezone.utc
MON = date(2026, 11, 9)


def t(d, h, m=0, tz=TOR):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=tz)


def day(n):
    return MON + timedelta(days=n)


@pytest.fixture
def store(app, client, world):
    w = world
    with app.app_context():
        Location.query.get(w.loc_a).timezone = "America/Toronto"
        Location.query.get(w.loc_a2).timezone = "America/Vancouver"
        db.session.commit()
    with app.app_context():
        w.mgr_up = w._user("uptown.mgr@a.test", "Uma Uptown", w.comp_a, w.loc_a2, w._role(w.loc_a2, "Manager"), rate=26)
        db.session.commit()
    for loc in (w.loc_a,):
        r = client.put("/compliance/policy", json={"location_id": loc, "pay_frequency": "weekly",
                                                   "pay_period_anchor": "2026-11-09"}, headers=w.headers(w.manager_a))
        assert r.status_code == 200, r.get_json()
    return w


def entry(app, user_id, start, end, shift_id=None, breaks=()):
    """breaks: (start, minutes, kind, paid)"""
    with app.app_context():
        e = TimeEntry(user_id=user_id, shift_id=shift_id, clock_in=start, clock_out=end,
                      total_minutes=None if end is None else int((end - start).total_seconds() // 60))
        db.session.add(e)
        db.session.flush()
        for bs, mins, kind, paid in breaks:
            db.session.add(BreakEntry(entry_id=e.entry_id, break_start=bs, break_end=bs + timedelta(minutes=mins),
                                      duration_minutes=mins, kind=kind, paid=paid))
        db.session.commit()
        return e.entry_id


def sheet(client, w, user_id, d=MON, as_user=None):
    with client.application.app_context():
        pid = PayPeriodService().period_for(w.loc_a, d).period_id
    r = client.get(f"/compliance/pay-periods/{pid}/timesheets/{user_id}", headers=w.headers(as_user or w.manager_a))
    assert r.status_code == 200, r.get_json()
    return pid, r.get_json()["timesheet"]


def kinds(app, user_id):
    with app.app_context():
        return sorted(e.kind for e in AttendanceException.query.filter_by(user_id=user_id)
                      if e.kind != "break_reminder")


def titles(app, user_id, notif_type="attendance"):
    with app.app_context():
        return [n.title for n in Notification.query.filter_by(user_id=user_id, notif_type=notif_type)]


# ── Scenario A: a normal day ─────────────────────────────────────────────────────────────────

def test_a_normal_day_lands_correctly_on_the_timesheet(app, client, store):
    w = store
    s = w.shift(w.loc_a, t(day(1), 9), hours=8, assign=[w.staff_a], status="published")
    entry(app, w.staff_a, t(day(1), 8, 58), t(day(1), 17, 2), shift_id=s,
          breaks=[(t(day(1), 12, 30), 30, "eating", False)])
    _, ts = sheet(client, w, w.staff_a)
    assert ts["worked_hours"] == 7.57            # 8 h 04 min on the clock − 30 min unpaid eating period
    assert ts["payable_hours"] == 7.57 and ts["overtime_hours"] == 0 and ts["regular_hours"] == 7.57
    assert ts["unpaid_eating_minutes"] == 30 and ts["scheduled_hours"] == 8.0
    assert ts["missing_punches"] == [] and ts["compliance_findings"] == []
    assert kinds(app, w.staff_a) == []


# ── Scenario B: late arrival ───────────────────────────────────────────────────────────────────

def test_b_late_arrival_recorded_notified_and_reviewable(app, client, store):
    w = store
    now = datetime.now(UTC).replace(microsecond=0)
    s = w.shift(w.loc_a, now - timedelta(minutes=10), hours=8, assign=[w.staff_a], status="published")
    with app.app_context():
        TimeEntryService().clock_in(user_id=w.staff_a, shift_id=s, latitude=0.0, longitude=0.0)
    assert kinds(app, w.staff_a) == ["late_arrival"]
    assert "Late arrival" in titles(app, w.manager_a) and "Late arrival" in titles(app, w.owner_a)
    assert titles(app, w.staff_a) == []          # by design: shown in My attendance, not pushed
    with app.app_context():
        exc = AttendanceException.query.filter_by(user_id=w.staff_a, kind="late_arrival").one()
        assert 9 <= exc.minutes <= 11 and exc.status == "open"
        eid = exc.exception_id
    mine = client.get("/compliance/exceptions/mine", headers=w.headers(w.staff_a)).get_json()["exceptions"]
    assert [e["kind"] for e in mine] == ["late_arrival"]
    assert client.post(f"/compliance/exceptions/{eid}/status", json={"status": "resolved", "note": "ok"},
                       headers=w.headers(w.staff_a)).status_code == 403
    r = client.post(f"/compliance/exceptions/{eid}/status", json={"status": "resolved", "note": "Bus delay, talked to Sam"},
                    headers=w.headers(w.manager_a))
    assert r.status_code == 200, r.get_json()
    with app.app_context():
        exc = AttendanceException.query.get(eid)
        assert exc.status == "resolved" and exc.resolved_by == w.manager_a
        h = exc.history[-1]
        assert (h["from"], h["to"], h["by"]) == ("open", "resolved", w.manager_a) and h["note"] == "Bus delay, talked to Sam"


def test_b_past_the_clock_in_window_the_manager_clocks_them_in_and_it_still_counts_late(app, store):
    w = store
    now = datetime.now(UTC).replace(microsecond=0)
    s = w.shift(w.loc_a, now - timedelta(minutes=25), hours=8, assign=[w.staff_a], status="published")
    with app.app_context():
        with pytest.raises(ValueError, match="window has passed"):
            TimeEntryService().clock_in(user_id=w.staff_a, shift_id=s, latitude=0.0, longitude=0.0)
        e = TimeEntryService().manager_clock_in(manager_user_id=w.manager_a, target_user_id=w.staff_a, shift_id=s)
        assert e.clock_in_source == "manager"
    assert kinds(app, w.staff_a) == ["late_arrival"]


# ── Scenario C: missed clock-in, then no-show ──────────────────────────────────────────────────

def test_c_missed_clock_in_once_then_no_show_once(app, client, store):
    w = store
    start = t(day(2), 9)
    s = w.shift(w.loc_a, start, hours=6, assign=[w.staff_a], status="published")
    with app.app_context():
        sweep = AttendanceService().sweep
        assert sweep(start + timedelta(minutes=10)) == []                      # inside the 15-minute window
        assert ("missed_clock_in", w.staff_a) in sweep(start + timedelta(minutes=16))
        assert sweep(start + timedelta(minutes=17)) == [] and sweep(start + timedelta(minutes=45)) == []
        assert ("no_show", w.staff_a) in sweep(start + timedelta(hours=6, minutes=1))
        assert sweep(start + timedelta(hours=6, minutes=2)) == []
    assert kinds(app, w.staff_a) == ["missed_clock_in", "no_show"]
    assert titles(app, w.staff_a) == ["You haven't clocked in"]
    assert titles(app, w.manager_a).count("Hasn't clocked in") == 1 and titles(app, w.manager_a).count("No-show") == 1
    with app.app_context():
        eid = AttendanceException.query.filter_by(user_id=w.staff_a, kind="no_show").one().exception_id
    assert client.post(f"/compliance/exceptions/{eid}/status", json={"status": "dismissed"},
                       headers=w.headers(w.manager_a)).status_code == 400          # a note is required
    assert client.post(f"/compliance/exceptions/{eid}/status", json={"status": "dismissed", "note": "Shift swapped by phone"},
                       headers=w.headers(w.manager_a)).status_code == 200


# ── Scenario D: missed clock-out, auto punch-out ───────────────────────────────────────────────

def test_d_missed_clock_out_then_auto_punch_out_keeps_the_real_clock_in(app, client, store):
    w = store
    client.put("/compliance/policy", json={"location_id": w.loc_a, "auto_punch_out_minutes": 60},
               headers=w.headers(w.manager_a))
    start = t(day(3), 10)
    s = w.shift(w.loc_a, start, hours=6, assign=[w.staff_a], status="published")
    eid = entry(app, w.staff_a, start - timedelta(minutes=3), None, shift_id=s,
                breaks=[(t(day(3), 13), 30, "eating", False)])
    end = start + timedelta(hours=6)
    with app.app_context():
        sweep = AttendanceService().sweep
        assert sweep(end + timedelta(minutes=10)) == []
        assert ("missed_clock_out", w.staff_a) in sweep(end + timedelta(minutes=16))
        assert sweep(end + timedelta(minutes=30)) == []
        assert ("auto_punch_out", w.staff_a) in sweep(end + timedelta(minutes=61))
        e = TimeEntry.query.get(eid)
        assert e.clock_in.astimezone(UTC) == (start - timedelta(minutes=3)).astimezone(UTC)   # real punch kept
        assert e.clock_out.astimezone(UTC) == end.astimezone(UTC)                              # scheduled end
        assert e.clock_out_source == "system" and e.auto_punched_out is True
        audit = TimeEntryAudit.query.filter_by(entry_id=eid, action="auto_punch_out").one()
        assert audit.changed_by is None and "auto punch-out" in audit.reason
        assert sweep(end + timedelta(minutes=62)) == []
    assert kinds(app, w.staff_a) == ["auto_punch_out", "missed_clock_out"]
    assert titles(app, w.staff_a) == ["You're still clocked in", "You were clocked out automatically"]
    _, ts = sheet(client, w, w.staff_a)
    assert ts["entries"][0]["auto_punched_out"] is True and ts["entries"][0]["clock_out_source"] == "system"
    assert ts["worked_hours"] == 5.55             # 6 h 03 min − 30 min eating period


# ── Scenario E: breaks (the rules engine, Toronto time) ────────────────────────────────────────

def _run(breaks, start=(9, 0), end=(17, 0), employee=None):
    d = day(0)
    e = WorkFact(entry_id=1, start=t(d, *start), end=t(d, *end), shift_id=1,
                 breaks=tuple(BreakFact(t(d, h, m), t(d, h, m) + timedelta(minutes=mins), kind, paid)
                              for h, m, mins, kind, paid in breaks))
    return evaluate_week(employee=employee or EmployeeFacts(user_id=1, hourly_rate=Decimal("20")),
                         policy=PolicyFacts(jurisdiction="CA-ON", week_start_day=0), tz=TOR, week_start=MON,
                         entries=[e])


def eat_codes(res):
    return [f.code for f in res.findings if f.code == "ON.EAT.PERIOD"]


def test_e_eating_period_timing():
    assert eat_codes(_run([(13, 0, 30, "eating", False)])) == []          # after 4 h: fine
    assert eat_codes(_run([(14, 0, 30, "eating", False)])) == []          # exactly 5 h: fine
    assert eat_codes(_run([(14, 30, 30, "eating", False)])) == ["ON.EAT.PERIOD"]   # after 5.5 h
    assert eat_codes(_run([])) == ["ON.EAT.PERIOD"]                       # none in 8 h
    assert eat_codes(_run([], end=(14, 0))) == []                         # 5 h shift needs none


def test_e_split_eating_needs_an_agreement():
    split = [(12, 0, 15, "eating", False), (13, 30, 15, "eating", False)]
    assert eat_codes(_run(split)) == ["ON.EAT.PERIOD"]
    agreed = EmployeeFacts(user_id=1, hourly_rate=Decimal("20"), split_eating_agreement=True)
    assert eat_codes(_run(split, employee=agreed)) == []


def test_e_paid_rest_break_counts_as_work_and_does_not_replace_eating():
    res = _run([(11, 0, 15, "rest", True), (13, 0, 30, "eating", False)])
    assert res.worked_minutes == 450 and res.rest_break_minutes == 15 and eat_codes(res) == []
    rest_only = _run([(11, 0, 15, "rest", True), (14, 0, 15, "rest", True)])
    assert eat_codes(rest_only) == ["ON.EAT.PERIOD"] and rest_only.worked_minutes == 480


def test_e_interrupted_eating_period_is_judged_by_what_was_actually_taken():
    """A 30-minute eating period cut short after 10 minutes and resumed later is two short breaks.
    The engine can't tell "interrupted" from "split"; without a split agreement it is flagged,
    which is the cautious answer. Limitation recorded in the audit report."""
    interrupted = [(12, 0, 10, "eating", False), (12, 40, 20, "eating", False)]
    assert eat_codes(_run(interrupted, end=(18, 0))) == ["ON.EAT.PERIOD"]


# ── Scenario F: overtime ───────────────────────────────────────────────────────────────────────

def week_of(app, w, user_id, days, h1=8, h2=18, loc_shift=None):
    for i in days:
        entry(app, user_id, t(day(i), h1), t(day(i), h2), shift_id=loc_shift,
              breaks=[(t(day(i), 12), 30, "eating", False)])


def test_f_below_at_and_across_the_44_hour_threshold(app, client, store):
    w = store
    week_of(app, w, w.staff_a, range(4))                       # 4 × 9.5 = 38 h
    _, ts = sheet(client, w, w.staff_a)
    assert ts["worked_hours"] == 38.0 and ts["overtime_hours"] == 0
    entry(app, w.staff_a, t(day(4), 8), t(day(4), 14), breaks=[(t(day(4), 12), 30, "eating", False)])  # 5.5 → 43.5
    entry(app, w.staff_a, t(day(5), 8), t(day(5), 12, 30))      # 4.5 h → 48.0, crosses 44 mid-shift
    _, ts = sheet(client, w, w.staff_a)
    assert ts["worked_hours"] == 48.0 and ts["overtime_hours"] == 4.0 and ts["regular_hours"] == 44.0
    last = ts["entries"][-1]
    assert last["worked_hours"] == 4.5 and last["overtime_hours"] == 4.0   # the last hours are the overtime hours


def test_f_confirmed_exemption_vs_title_only(app, client, store):
    w = store
    with app.app_context():
        from models import Employment
        emp_id = Employment.query.filter_by(user_id=w.staff_a, location_id=w.loc_a).one().emp_id
    week_of(app, w, w.staff_a, range(5))                       # 47.5 h
    with app.app_context():
        from models import Employment
        e = Employment.query.get(emp_id)
        e.labor_classification = "manager_supervisor"           # set before the audit fix: no confirmation
        db.session.commit()
    _, ts = sheet(client, w, w.staff_a)
    assert ts["overtime_hours"] == 3.5
    assert any(f["code"] == "ON.CLASS.REVIEW" for f in ts["compliance_findings"])
    r = client.put(f"/compliance/classification/{emp_id}", json={
        "labor_classification": "manager_supervisor", "duties_confirmed": True,
        "duties_basis": "Kitchen manager: ordering, scheduling, hiring; cooks only to cover sick calls."},
        headers=w.headers(w.owner_a))
    assert r.status_code == 200, r.get_json()
    _, ts = sheet(client, w, w.staff_a)
    assert ts["overtime_hours"] == 0
    assert not any(f["code"] == "ON.CLASS.REVIEW" for f in ts["compliance_findings"])


def test_f_hours_agreement_allows_long_days_but_not_less_overtime(app, client, store):
    w = store
    with app.app_context():
        from models import Employment
        emp_id = Employment.query.filter_by(user_id=w.staff_a, location_id=w.loc_a).one().emp_id
    client.put(f"/compliance/classification/{emp_id}", json={"daily_hours_agreement": 10},
               headers=w.headers(w.manager_a))
    week_of(app, w, w.staff_a, range(5))
    _, ts = sheet(client, w, w.staff_a)
    codes = {f["code"] for f in ts["compliance_findings"]}
    assert "ON.HOURS.DAILY" not in codes and ts["overtime_hours"] == 3.5


def test_f_overnight_shift_and_two_stores_count_once(app, client, store):
    """Sam works Downtown (Toronto) Mon–Thu and one overnight shift at Uptown (Vancouver) on Fri.
    Hours at both stores of the same employer count together for overtime, each hour once."""
    w = store
    week_of(app, w, w.staff_a, range(4))                                       # 38 h Downtown
    up = w.shift(w.loc_a2, t(day(4), 22, tz=VAN), hours=9, assign=[w.staff_a], status="published")
    entry(app, w.staff_a, t(day(4), 22, tz=VAN), t(day(5), 7, tz=VAN), shift_id=up,
          breaks=[(t(day(5), 2, tz=VAN), 30, "eating", False)])                 # 8.5 h → 46.5
    _, ts = sheet(client, w, w.staff_a)                                         # Downtown timesheet
    assert ts["worked_hours"] == 38.0 and ts["overtime_hours"] == 0
    with app.app_context():
        pid_up = PayPeriodService().period_for(w.loc_a2, day(4)).period_id
    up_ts = client.get(f"/compliance/pay-periods/{pid_up}/timesheets/{w.staff_a}",
                       headers=w.headers(w.mgr_up)).get_json()["timesheet"]
    assert up_ts["worked_hours"] == 8.5 and up_ts["overtime_hours"] == 2.5     # 46.5 − 44, on the last shift
    assert ts["worked_hours"] + up_ts["worked_hours"] == 46.5


# ── Scenario G: the pay-period lifecycle ───────────────────────────────────────────────────────

def test_g_full_pay_period_lifecycle(app, client, store):
    w = store
    week_of(app, w, w.staff_a, range(5))                                       # 47.5 h, 3.5 OT
    entry(app, w.staff_a2, t(day(0), 9), t(day(0), 13))
    open_id = entry(app, w.staff_a2, t(day(1), 9), None)                       # forgot to clock out
    pid, ts = sheet(client, w, w.staff_a)
    post = lambda who, path, **b: client.post(f"/compliance/pay-periods/{pid}/{path}", json=b, headers=w.headers(who))
    period = client.get(f"/compliance/pay-periods/{pid}", headers=w.headers(w.manager_a)).get_json()
    assert {s["user_id"] for s in period["timesheets"]} == {w.staff_a, w.staff_a2}
    # missing punch blocks approval
    r = post(w.manager_a, "approve", user_id=w.staff_a2)
    assert r.status_code == 400 and "no clock-out" in r.get_json()["error"]
    assert post(w.manager_a, "approve", user_id=w.staff_a).status_code == 200
    assert post(w.manager_a, "close").status_code == 400                       # not everyone approved
    with app.app_context():
        TimeEntryService().correct_entry(manager_user_id=w.manager_a, entry_id=open_id, reason="Left at 1pm per schedule",
                                         clock_out="2026-11-10T13:00")
    assert post(w.manager_a, "approve", user_id=w.staff_a2).status_code == 200
    assert post(w.manager_a, "close").status_code == 200
    with app.app_context():
        assert PayPeriod.query.get(pid).status == "closed"
    # closed: nothing changes, not even by an owner, until reopened
    with app.app_context():
        with pytest.raises(ValueError, match="closed pay period"):
            TimeEntryService().correct_entry(manager_user_id=w.owner_a, entry_id=open_id, reason="typo fix",
                                             clock_out="2026-11-10T13:30")
    assert post(w.manager_a, "reopen", reason="Wrong").status_code == 403
    csv_text = client.get(f"/compliance/pay-periods/{pid}/export.csv", headers=w.headers(w.manager_a)).get_data(as_text=True)
    lines = [ln for ln in csv_text.splitlines() if ln.strip()]
    header = lines[0].split(",")
    rows = {r.split(",")[header.index("employee_id")]: dict(zip(header, r.split(","))) for r in lines[1:]}
    assert set(rows) == {str(w.staff_a), str(w.staff_a2)}
    sam = rows[str(w.staff_a)]
    assert (sam["worked_hours"], sam["regular_hours"], sam["overtime_hours"], sam["hourly_rate"]) == ("47.5", "44.0", "3.5", "20.00")
    # change the rate after approval: the export (from snapshots) must not move
    with app.app_context():
        from models import Employment
        Employment.query.filter_by(user_id=w.staff_a, location_id=w.loc_a).one().hourly_rate = Decimal("99")
        db.session.commit()
    again = client.get(f"/compliance/pay-periods/{pid}/export.csv", headers=w.headers(w.manager_a)).get_data(as_text=True)
    assert again == csv_text and ",99.00," not in again        # the frozen rate, not today's
    # reopen as owner with a reason, then the history tells the whole story
    assert post(w.owner_a, "reopen", reason="Add a missed tip-out").status_code == 200
    with app.app_context():
        actions = [h["action"] for h in PayPeriod.query.get(pid).history]
        assert actions[-2:] == ["closed", "reopened"]


def test_g_correction_cannot_move_time_into_a_closed_period(app, client, store):
    """Audit defect: a correction could move an entry's clock-in back into a closed period."""
    w = store
    e1 = entry(app, w.staff_a, t(day(0), 9), t(day(0), 13))                   # week 1
    e2 = entry(app, w.staff_a, t(day(7), 9), t(day(7), 13))                   # week 2 (open)
    pid1, _ = sheet(client, w, w.staff_a)
    assert client.post(f"/compliance/pay-periods/{pid1}/approve", json={"user_id": w.staff_a},
                       headers=w.headers(w.manager_a)).status_code == 200
    assert client.post(f"/compliance/pay-periods/{pid1}/close", headers=w.headers(w.manager_a)).status_code == 200
    with app.app_context():
        with pytest.raises(ValueError, match="closed pay period"):
            TimeEntryService().correct_entry(manager_user_id=w.manager_a, entry_id=e2, reason="wrong week",
                                             clock_in="2026-11-15T22:00")
        assert TimeEntry.query.get(e2).clock_in.astimezone(UTC) == t(day(7), 9).astimezone(UTC)
    assert e1


def test_g_correction_after_approval_withdraws_the_approval(app, client, store):
    """Audit defect: a correction after approval left the approval in place, so the approved
    snapshot silently disagreed with the record."""
    w = store
    eid = entry(app, w.staff_a, t(day(0), 9), t(day(0), 13))
    pid, _ = sheet(client, w, w.staff_a)
    assert client.post(f"/compliance/pay-periods/{pid}/approve", json={"user_id": w.staff_a},
                       headers=w.headers(w.manager_a)).status_code == 200
    with app.app_context():
        TimeEntryService().correct_entry(manager_user_id=w.manager_a, entry_id=eid, reason="Stayed late for inventory",
                                         clock_out="2026-11-09T15:00")
        assert TimesheetApproval.query.filter_by(period_id=pid, user_id=w.staff_a).first() is None
        hist = PayPeriod.query.get(pid).history
        assert hist[-1]["action"] == "approval_withdrawn" and hist[-1]["entry_id"] == eid and hist[-1]["by"] == w.manager_a
    _, ts = sheet(client, w, w.staff_a)
    assert ts["approved"] is False and ts["worked_hours"] == 6.0


# ── Scenario H: multi-store ────────────────────────────────────────────────────────────────────

def test_h_loaned_shift_uses_the_store_where_it_was_worked(app, client, store):
    """A Downtown employee covers one Uptown shift: that shift appears on Uptown's timesheet in
    Vancouver time, not on Downtown's, and each store sees its own hours once."""
    w = store
    entry(app, w.staff_a, t(day(1), 9), t(day(1), 15), breaks=[(t(day(1), 12), 30, "eating", False)])
    up = w.shift(w.loc_a2, t(day(2), 9, tz=VAN), hours=6, assign=[w.staff_a], status="published")
    entry(app, w.staff_a, t(day(2), 9, tz=VAN), t(day(2), 15, tz=VAN), shift_id=up,
          breaks=[(t(day(2), 12, tz=VAN), 30, "eating", False)])
    _, down = sheet(client, w, w.staff_a)
    assert down["worked_hours"] == 5.5 and [e["date"] for e in down["entries"]] == ["2026-11-10"]
    with app.app_context():
        pid_up = PayPeriodService().period_for(w.loc_a2, day(2)).period_id
    up_ts = client.get(f"/compliance/pay-periods/{pid_up}/timesheets/{w.staff_a}",
                       headers=w.headers(w.mgr_up)).get_json()["timesheet"]
    assert up_ts["worked_hours"] == 5.5 and [e["date"] for e in up_ts["entries"]] == ["2026-11-11"]


def test_h_shift_crossing_midnight_in_store_time(app, client, store):
    """A closing shift 18:00–02:00 Toronto sits on the day it started, in store time."""
    w = store
    entry(app, w.staff_a, t(day(1), 18), t(day(2), 2), breaks=[(t(day(1), 22), 30, "eating", False)])
    _, ts = sheet(client, w, w.staff_a)
    assert ts["worked_hours"] == 7.5 and ts["entries"][0]["date"] == "2026-11-10"
