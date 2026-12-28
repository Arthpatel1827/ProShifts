"""M7.1 (review R7): genuinely simultaneous requests against PostgreSQL.

Each request runs in its own thread with its own Flask app context, so its own SQLAlchemy session
and its own PostgreSQL connection (asserted through pg_backend_pid()). A barrier releases the
requests together; where noted, a short delay inside one request holds it at a known point so both
interleavings are exercised deterministically. Synthetic data only.
"""
import threading
import time
from datetime import date

from extensions import db
from models import HolidayEarningsRecord, HolidayEntitlement, PayPeriod, TimesheetApproval
from services.pay_period_service import PayPeriodService
from tests.test_m71_review import DAY_OFF, NON_WORKING, others_decided, punch, shift_only
from tests.test_public_holidays import NYD, decide, ent, history_from, hw, record, sheet, t  # noqa: F401

PIDS = []
ORIG_BUILD = PayPeriodService.build_timesheet


def run_together(app, calls, delays=None):
    """Start every call at the same moment, each in its own thread and session."""
    barrier = threading.Barrier(len(calls))
    out = [None] * len(calls)

    def worker(i, fn):
        c = app.test_client()
        barrier.wait(timeout=30)
        if delays and delays[i]:
            time.sleep(delays[i])
        r = fn(c)
        out[i] = (r.status_code, r.get_json(silent=True))
    threads = [threading.Thread(target=worker, args=(i, f)) for i, f in enumerate(calls)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=120)
        assert not th.is_alive(), "a request hung (deadlock?)"
    return out


def slow_build(monkeypatch, seconds, when=lambda approving: approving):
    """Hold approve() after it has built (and locked) its sheet, and record each session's backend pid."""
    orig = PayPeriodService.build_timesheet

    def wrapped(self, p, user_id, approving=False):
        PIDS.append(db.session.execute(db.text("select pg_backend_pid()")).scalar())
        s = orig(self, p, user_id, approving)
        if when(approving):
            time.sleep(seconds)
        return s
    monkeypatch.setattr(PayPeriodService, "build_timesheet", wrapped)


def _nyd_ready(app, w):
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **DAY_OFF)
    pid, _ = sheet(w, NYD)
    return ent_id, pid


def test_approve_vs_approve_one_payment(app, hw, monkeypatch):
    w = hw
    ent_id, pid = _nyd_ready(app, w)
    PIDS.clear()
    slow_build(monkeypatch, 0.3)
    h = w.headers(w.owner_a)
    post = lambda c: c.post(f"/compliance/pay-periods/{pid}/approve", json={"user_id": w.staff_a}, headers=h)  # noqa: E731
    for round_ in range(3):
        res = run_together(app, [post, post])
        codes = sorted(c for c, _ in res)
        assert codes == [200, 400], res
        assert any(b and b.get("error") == "Already approved" for _, b in res)
        with app.app_context():
            assert TimesheetApproval.query.filter_by(period_id=pid, user_id=w.staff_a).count() == 1
            e = HolidayEntitlement.query.get(ent_id)
            assert e.holiday_period_id == pid and e.frozen["holiday"]["holiday_pay"] == "166.40"
            snap = TimesheetApproval.query.filter_by(period_id=pid, user_id=w.staff_a).one().snapshot
            assert snap["holiday_pay"] == "166.40"
        if round_ < 2:
            r = w.client.post(f"/compliance/pay-periods/{pid}/unapprove", json={"user_id": w.staff_a}, headers=h)
            assert r.status_code == 200, r.get_json()
    assert len(set(PIDS)) >= 2                                   # independent PostgreSQL sessions


def test_approve_vs_decision_edit_both_orders(app, hw, monkeypatch):
    w = hw
    ent_id, pid = _nyd_ready(app, w)
    h_owner, h_mgr = w.headers(w.owner_a), w.headers(w.manager_a)
    approve = lambda c: c.post(f"/compliance/pay-periods/{pid}/approve", json={"user_id": w.staff_a}, headers=h_owner)  # noqa: E731
    edit = lambda c: c.put(f"/compliance/holidays/{ent_id}/decision", json={  # noqa: E731
        "qualification": "failed", "note": "No call, no show on Dec 31 (synthetic)"}, headers=h_mgr)
    # (a) approval is held after building its sheet; the edit lands first: the approval must not
    #     freeze the old decision.
    slow_build(monkeypatch, 0.5)
    (a_code, a_body), (e_code, _) = run_together(app, [approve, edit], delays=[0, 0.1])
    assert (a_code, e_code) == (409, 200), (a_code, a_body)
    with app.app_context():
        e = HolidayEntitlement.query.get(ent_id)
        assert TimesheetApproval.query.filter_by(period_id=pid, user_id=w.staff_a).count() == 0
        assert e.facts["qualification"] == "failed" and not e.frozen
    # (b) the approval has locked and frozen the holiday row (not yet committed) when the edit
    #     arrives: the edit waits on the row lock, then finds the decision locked.
    from services.holiday_service import HolidayService
    monkeypatch.setattr(PayPeriodService, "build_timesheet", ORIG_BUILD)
    orig_freeze = HolidayService.freeze

    def slow_freeze(self, *a, **k):
        orig_freeze(self, *a, **k)
        time.sleep(0.5)
    monkeypatch.setattr(HolidayService, "freeze", slow_freeze)
    decide(w, ent_id, **DAY_OFF)
    (a_code, _), (e_code, e_body) = run_together(app, [approve, edit], delays=[0, 0.25])
    assert (a_code, e_code) == (200, 400), e_body
    assert "approved timesheet" in e_body["error"]
    with app.app_context():
        e = HolidayEntitlement.query.get(ent_id)
        a = TimesheetApproval.query.filter_by(period_id=pid, user_id=w.staff_a).one()
        assert e.facts["qualification"] == "met" and a.snapshot["holiday_pay"] == "166.40"
        assert e.frozen["approvals"][str(pid)]["basis"]                          # the basis that was approved


def test_approve_vs_close_never_closes_without_the_holiday_payment(app, hw, monkeypatch):
    w = hw
    ent_id, pid = _nyd_ready(app, w)
    others_decided(app, w, NYD)
    h = w.headers(w.owner_a)
    approve = lambda c: c.post(f"/compliance/pay-periods/{pid}/approve", json={"user_id": w.staff_a}, headers=h)  # noqa: E731
    close = lambda c: c.post(f"/compliance/pay-periods/{pid}/close", headers=h)  # noqa: E731
    # (a) close first: it holds the period lock while it checks; approve waits, close refuses.
    slow_build(monkeypatch, 0.4, when=lambda approving: not approving)
    (a_code, _), (c_code, c_body) = run_together(app, [approve, close], delays=[0.15, 0])
    assert (a_code, c_code) == (200, 400) and "Sam Staff" in c_body["error"]
    with app.app_context():
        assert PayPeriod.query.get(pid).status == "open"
    # (b) approve first, close right behind it: close waits for the approval and then succeeds.
    w.client.post(f"/compliance/pay-periods/{pid}/unapprove", json={"user_id": w.staff_a}, headers=h)
    slow_build(monkeypatch, 0.4)
    (a_code, _), (c_code, c_body) = run_together(app, [approve, close], delays=[0, 0.15])
    assert (a_code, c_code) == (200, 200), c_body
    csv_text = w.client.get(f"/compliance/pay-periods/{pid}/export.csv", headers=h).get_data(as_text=True)
    assert "166.40" in csv_text
    with app.app_context():
        assert TimesheetApproval.query.filter_by(period_id=pid).count() == 1


def test_simultaneous_overlapping_earnings_imports(app, hw):
    w = hw
    history_from(app, w, date(2026, 12, 28))
    h = w.headers(w.owner_a)

    def post(ref, kind="earnings"):
        body = {"location_id": w.loc_a, "user_id": w.staff_a, "kind": kind, "start_date": "2026-11-30",
                "end_date": "2026-12-27", "regular_wages": "3200.00" if kind == "earnings" else None,
                "vacation_pay": "128.00", "external_reference": ref}
        return lambda c: c.post("/compliance/holiday-earnings", json=body, headers=h)
    res = run_together(app, [post(f"E-{i}") for i in range(4)] + [post("V-1", "vacation_pay")])
    codes = sorted(c for c, _ in res)
    assert codes == [201, 400, 400, 400, 400], res
    with app.app_context():
        assert HolidayEarningsRecord.query.filter_by(user_id=w.staff_a, voided_at=None).count() == 1


def test_simultaneous_first_views_create_one_entitlement_each(app, hw):
    w = hw
    h = w.headers(w.owner_a)
    view = lambda c: c.get(f"/compliance/holidays?location_id={w.loc_a}&start=2026-12-25&end=2027-01-01", headers=h)  # noqa: E731
    res = run_together(app, [view] * 6)
    assert all(c == 200 for c, _ in res), res
    with app.app_context():
        rows = HolidayEntitlement.query.all()
        keys = [(r.user_id, r.holiday_date) for r in rows]
        assert len(keys) == len(set(keys)) and len(keys) == 4 * 3     # 4 covered people (owner too, R12) x 3


def test_two_stores_approve_the_same_holiday_at_once(app, hw, monkeypatch):
    """Worked at Uptown at premium, paid at Downtown: both timesheets approve together; the
    decision is locked by both and the holiday pay is frozen once, at the pay store."""
    from tests.test_m71_review import payroll_store, second_store_job
    w = hw
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    second_store_job(app, w)
    payroll_store(w, w.loc_a, "2026-01-01")
    sid = shift_only(app, w, NYD, loc=w.loc_a2)
    punch(app, w.staff_a, sid, t(NYD, 9), t(NYD, 17))
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, ordinary_working_day=True, on_vacation=False, work_arrangement="required",
           compensation="premium", qualification="met", note=NON_WORKING["note"])
    with app.app_context():
        mgr_up = w._user("up.mgr@a.test", "Uma Uptown", w.comp_a, w.loc_a2, w._role(w.loc_a2, "Manager"), rate=25)
        db.session.commit()
    pid_down, down = sheet(w, NYD)
    pid_up, up = sheet(w, NYD, loc=w.loc_a2, who=mgr_up)
    assert (down["holiday_pay"], up["premium_pay"], up["holiday_pay"]) == ("166.40", "240.00", "0.00")
    slow_build(monkeypatch, 0.3)
    res = run_together(app, [
        lambda c: c.post(f"/compliance/pay-periods/{pid_down}/approve", json={"user_id": w.staff_a},
                         headers=w.headers(w.owner_a)),
        lambda c: c.post(f"/compliance/pay-periods/{pid_up}/approve", json={"user_id": w.staff_a},
                         headers=w.headers(mgr_up))])
    assert [c for c, _ in res] == [200, 200], res
    with app.app_context():
        e = HolidayEntitlement.query.get(ent_id)
        assert e.holiday_period_id == pid_down and set(e.frozen["approvals"]) == {str(pid_down), str(pid_up)}
