"""M7.1 second follow-up (Dec 31, 2026): an outstanding payment is never lost to a lookback window.

Review item: the 120-day carry-forward lookback must never silently discard a payment that is
still owed. Each test records a provider holiday payment (Jan 1, 2027 holiday, $171.25) whose
pay date falls in pay periods that are already closed, then looks N days later.

Written and run against 96c2cbd0 before any fix; the report lists the before results.
Synthetic data only.
"""
from datetime import date, datetime, timedelta, timezone

import pytest

from extensions import db
from models import Employment
from services.pay_period_service import PayPeriodService
from utils import timezones as tzu
from tests.test_m71_review import close, csv_row, export, others_decided, put
from tests.test_public_holidays import NYD, approve, decide, ent, hw, sheet  # noqa: F401

UTC = timezone.utc
AMOUNT = "171.25"
DAYS = [119, 120, 121, 180, 365]


def _monday_on_or_after(d):
    return d + timedelta(days=(7 - d.weekday()) % 7)


def _close_periods(app, w, first, until):
    """Setup: every pay period at store A from the one containing `first` up to the day before
    `until` is closed, as if each had been closed with nothing owed in it. Returns how many."""
    n = 0
    with app.app_context():
        svc, d = PayPeriodService(), first
        while d < until:
            p = svc.period_for(w.loc_a, d)
            p.status, p.closed_by, p.closed_at = "closed", w.owner_a, datetime(2026, 12, 31)
            d, n = p.end_date + timedelta(days=1), n + 1
        db.session.commit()
    return n


def _owed_in_closed_periods(app, w, monkeypatch, n_days):
    """A provider payment due `n_days` before the Monday that starts the first open period.
    The due date is that Monday minus n_days, so the first open period starts exactly n_days
    after the payment was due, and every period in between is closed."""
    target = _monday_on_or_after(NYD + timedelta(days=n_days))
    due = target - timedelta(days=n_days)
    later = datetime(target.year, target.month, target.day, 17, tzinfo=UTC) + timedelta(days=8)
    monkeypatch.setattr(tzu, "utc_now", lambda: later)                # the target week has ended
    closed = _close_periods(app, w, due, target)
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, room_and_board=True)
    r = put(w, f"/compliance/holidays/{ent_id}/external",
            {"amount": AMOUNT, "reference": "PROV-OUT", "pay_date": due.isoformat()}, who=w.owner_a)
    assert r.status_code == 200, r.get_json()
    return ent_id, due, target, closed


def _parts(ts):
    return [p for i in ts["holidays"] for p in i["payable"]]


@pytest.mark.parametrize("n_days", DAYS)
def test_payment_outstanding_n_days_is_paid_in_the_first_open_period(app, hw, monkeypatch, n_days):
    w = hw
    _, due, target, closed = _owed_in_closed_periods(app, w, monkeypatch, n_days)
    assert closed == -(-n_days // 7) and closed > 1                    # spans many closed periods
    _, ts = sheet(w, target)
    parts = _parts(ts)
    assert parts, f"the ${AMOUNT} due {due} is missing from the first open period {target}"
    assert (ts["holiday_pay"], parts[0]["carried_from"]) == (AMOUNT, due.isoformat())


@pytest.mark.parametrize("n_days", DAYS)
def test_carried_payment_records_its_due_date_and_is_flagged_overdue(app, hw, monkeypatch, n_days):
    w = hw
    ent_id, due, target, _ = _owed_in_closed_periods(app, w, monkeypatch, n_days)
    _, ts = sheet(w, target)
    part = _parts(ts)[0]
    assert (part["due_date"], part["overdue"]) == (due.isoformat(), True)
    r = w.client.get(f"/compliance/holidays/outstanding?location_id={w.loc_a}&as_of={target}",
                     headers=w.headers(w.owner_a))
    assert r.status_code == 200, r.get_data(as_text=True)
    mine = [o for o in r.get_json()["outstanding"] if o["ent_id"] == ent_id]
    assert len(mine) == 1
    o = mine[0]
    assert (o["part"], o["amount"], o["due_date"], o["days_outstanding"], o["overdue"]) == \
        ("holiday", AMOUNT, due.isoformat(), n_days, True)
    assert o["pays_in_period"]["start_date"] == target.isoformat()


@pytest.mark.parametrize("n_days", [121, 180, 365])
def test_terminated_employee_with_an_outstanding_payment_is_listed_and_paid_once(app, hw, monkeypatch, n_days):
    w = hw
    with app.app_context():
        for e in Employment.query.filter_by(user_id=w.staff_a).all():
            e.status, e.end_date = "terminated", date(2027, 1, 3)       # left right after the holiday
        db.session.commit()
    ent_id, due, target, _ = _owed_in_closed_periods(app, w, monkeypatch, n_days)
    with app.app_context():
        pid = PayPeriodService().period_for(w.loc_a, target).period_id
    r = w.client.get(f"/compliance/pay-periods/{pid}", headers=w.headers(w.owner_a))
    listed = [s for s in r.get_json()["timesheets"] if s["user_id"] == w.staff_a]
    assert listed and listed[0]["holiday_pay"] == AMOUNT                 # on the period's list, no shifts
    approve(w, pid)
    others_decided(app, w, NYD)
    close(w, pid)
    row = csv_row(export(w, pid), w.staff_a)
    assert (row["holiday_pay"], row["total_pay"]) == (AMOUNT, AMOUNT)
    assert f"carried from {due}" in row["holiday_detail"] and "overdue" in row["holiday_detail"]
    # Exported is not paid (review Jan 1, P01): listed as exported until settlement is confirmed,
    # then off the list. The next period never pays it again either way.
    def listed_now():
        r = w.client.get(f"/compliance/holidays/outstanding?location_id={w.loc_a}&as_of={target + timedelta(days=1)}",
                         headers=w.headers(w.owner_a))
        return [o["lifecycle"] for o in r.get_json()["outstanding"] if o["ent_id"] == ent_id]
    assert listed_now() == ["exported"]
    r = w.client.post(f"/compliance/holidays/{ent_id}/settlement", json={
        "part": "holiday", "reference": "PROV-PAID", "settled_on": target.isoformat()}, headers=w.headers(w.owner_a))
    assert r.status_code == 200, r.get_json()
    assert listed_now() == []
    _, nxt = sheet(w, target + timedelta(days=7))
    assert nxt["holiday_pay"] == "0.00"


def test_close_refuses_while_a_carried_payment_for_someone_off_the_list_is_unapproved(app, hw, monkeypatch):
    """The first open period can't be closed past a carried payment: closing would discard it."""
    w = hw
    with app.app_context():
        for e in Employment.query.filter_by(user_id=w.staff_a).all():
            e.status, e.end_date = "terminated", date(2027, 1, 3)
        db.session.commit()
    _, due, target, _ = _owed_in_closed_periods(app, w, monkeypatch, 365)
    with app.app_context():
        pid = PayPeriodService().period_for(w.loc_a, target).period_id
    others_decided(app, w, NYD)
    r = w.client.post(f"/compliance/pay-periods/{pid}/close", headers=w.headers(w.owner_a))
    # Review P09: the exact refusal, naming the person, then a positive control: approve and close.
    assert r.status_code == 400 and r.get_json()["error"] == "Approve every timesheet first: Sam Staff", r.get_json()
    approve(w, pid)
    r = w.client.post(f"/compliance/pay-periods/{pid}/close", headers=w.headers(w.owner_a))
    assert r.status_code == 200, r.get_json()
    assert csv_row(export(w, pid), w.staff_a)["holiday_pay"] == AMOUNT


def test_undecided_holiday_a_year_old_stays_outstanding_until_decided(app, hw, monkeypatch):
    w = hw
    later = datetime(2028, 1, 10, 17, tzinfo=UTC)
    monkeypatch.setattr(tzu, "utc_now", lambda: later)
    ent_id = ent(app, w, NYD)                                           # never decided
    r = w.client.get(f"/compliance/holidays/outstanding?location_id={w.loc_a}&as_of=2028-01-03",
                     headers=w.headers(w.owner_a))
    assert r.status_code == 200, r.get_data(as_text=True)
    mine = [o for o in r.get_json()["outstanding"] if o["ent_id"] == ent_id]
    assert mine and mine[0]["status"] == "needs_decision" and mine[0]["days_outstanding"] == 367
