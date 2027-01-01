"""Independent review of d40feed2 (Jan 1, 2027): regression tests written before each fix.

Each test names the finding it reproduces (P01-P12, P10). Synthetic data only. The tests go
through the public service paths (approve, close, export) unless a test says why not.
"""
import csv
import io
from datetime import date, datetime, timedelta, timezone

import pytest

from extensions import db
from models import Employment
from services.pay_period_service import PayPeriodService
from utils import timezones as tzu
from tests.test_m71_review import close, csv_row, export, others_decided, put
from tests.test_public_holidays import (NYD, approve, decide, ent, history_from, hw, record,  # noqa: F401  # noqa: F401  (pytest fixture)
                                        sheet)

UTC = timezone.utc
NON_WORKING = dict(ordinary_working_day=False, on_vacation=False, work_arrangement="none", qualification="met",
                   note="Worked the last and first scheduled days (payroll records)")


def at(monkeypatch, d, h=17):
    """Set the business clock to store-local afternoon of day d (Toronto is UTC-5 in winter)."""
    monkeypatch.setattr(tzu, "utc_now", lambda: datetime(d.year, d.month, d.day, h + 5, tzinfo=UTC))


def terminate(app, w, end, user=None):
    with app.app_context():
        for e in Employment.query.filter_by(user_id=user or w.staff_a).all():
            e.status, e.end_date = "terminated", end
        db.session.commit()


def roster(w, pid):
    r = w.client.get(f"/compliance/pay-periods/{pid}", headers=w.headers(w.owner_a))
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def period_id(app, w, d):
    with app.app_context():
        return PayPeriodService().period_for(w.loc_a, d).period_id


# ═════════════════════════════════════════════════════════════════════════════════════════════
# P12. A terminated worker with no time or shift, owed a substitute payout on the end date.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def _terminated_payout(app, w, monkeypatch, substitute=None, worked_holiday_week=False):
    """Jan 1 holiday on a non-working day (substitute owed). Employment ends Wed Jan 6 inside the
    open Jan 4-10 week. No shifts, no time. The s. 32 payout is ($3,200 + $128) / 20 = $166.40."""
    history_from(app, w, date(2026, 12, 28))
    record(app, w, date(2026, 11, 30), date(2026, 12, 27), "3200.00", "128.00")
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **NON_WORKING)
    if substitute:
        r = put(w, f"/compliance/holidays/{ent_id}/substitute",
                {"substitute_date": substitute, "statement_given_on": "2026-12-20"}, who=w.owner_a)
        assert r.status_code == 200, r.get_json()
    others_decided(app, w, NYD)
    if worked_holiday_week:
        # The holiday's own week (Dec 28 - Jan 3) had a shift, was approved and closed before the
        # termination: the holiday decision is then locked by that approval.
        from tests.test_public_holidays import entry, t
        entry(app, w.staff_a, t(date(2026, 12, 29), 9), t(date(2026, 12, 29), 17), shift_loc=w.loc_a, w=w)
        at(monkeypatch, date(2027, 1, 4), 9)
        dec28 = period_id(app, w, date(2026, 12, 28))
        approve(w, dec28)
        close(w, dec28)
    terminate(app, w, date(2027, 1, 6))
    at(monkeypatch, date(2027, 1, 12))                      # the Jan 4-10 week has ended
    return ent_id, period_id(app, w, date(2027, 1, 4))


@pytest.mark.parametrize("worked", [False, True], ids=["no_prior_approval", "holiday_week_approved_closed"])
@pytest.mark.parametrize("substitute", [None, "2027-01-20"], ids=["unscheduled", "later_substitute"])
def test_p12_terminated_payout_is_on_the_roster_blocks_close_and_is_exported_once(app, hw, monkeypatch, substitute,
                                                                                 worked):
    w = hw
    _, pid = _terminated_payout(app, w, monkeypatch, substitute, worked)
    # Close first, before anyone opens a timesheet: the person must be found by the close itself.
    r = w.client.post(f"/compliance/pay-periods/{pid}/close", headers=w.headers(w.owner_a))
    assert r.status_code == 400 and "Sam Staff" in r.get_json()["error"], r.get_json()
    people = {s["user_id"]: s for s in roster(w, pid)["timesheets"]}
    assert w.staff_a in people, "terminated worker owed a payout is missing from the Jan 4-10 roster"
    assert people[w.staff_a]["holiday_pay"] == "166.40"
    approve(w, pid)
    close(w, pid)
    text = export(w, pid)
    assert csv_row(text, w.staff_a)["holiday_pay"] == "166.40"
    rows = [r for r in csv.DictReader(io.StringIO(text)) if r["holiday_pay"] not in ("", "0.00")]
    assert [(r["employee_id"], r["holiday_pay"]) for r in rows] == [(str(w.staff_a), "166.40")]   # one row, once
    _, nxt = sheet(w, date(2027, 1, 11))
    assert nxt["holiday_pay"] == "0.00"                     # never paid again


# ═════════════════════════════════════════════════════════════════════════════════════════════
# Helpers for P01-P06: a provider amount for Jan 1, 2027 paid in the Jan 4-10 week.
# ═════════════════════════════════════════════════════════════════════════════════════════════

AMOUNT = "171.25"


def outstanding(w, as_of=None, include=None, who=None):
    q = f"/compliance/holidays/outstanding?location_id={w.loc_a}"
    q += f"&as_of={as_of}" if as_of else ""
    q += f"&include={include}" if include else ""
    r = w.client.get(q, headers=w.headers(who or w.owner_a))
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def rows_for(out, user_id, part=None, holiday=NYD):
    """Rows for one employee and holiday (the inventory also lists every 2026 holiday of these
    synthetic jobs, which started Jan 1, 2026 with no records start set)."""
    return [r for r in out["outstanding"] if r["user_id"] == user_id and (part is None or r["part"] == part)
            and r["holiday_date"] == holiday.isoformat()]


def provider(w, ent_id, pay_date, who=None, amount=AMOUNT, **extra):
    return put(w, f"/compliance/holidays/{ent_id}/external",
               {"amount": amount, "reference": "PROV-J1", "pay_date": pay_date, **extra}, who=who or w.owner_a)


def settle(w, ent_id, part="holiday", who=None, **body):
    return w.client.post(f"/compliance/holidays/{ent_id}/settlement",
                         json={"part": part, "reference": "PROV-PAID-1", "settled_on": "2027-01-12", **body},
                         headers=w.headers(who or w.owner_a))


def _provider_due_jan5(app, w, monkeypatch, when=date(2027, 1, 12)):
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, room_and_board=True)
    others_decided(app, w, NYD)
    at(monkeypatch, when)
    assert provider(w, ent_id, "2027-01-05").status_code == 200
    return ent_id, period_id(app, w, date(2027, 1, 4))


# ═════════════════════════════════════════════════════════════════════════════════════════════
# P01. Approval is not payment: an item stays listed through approval, close and export until
# its settlement is confirmed; a re-export replaces the earlier file and says by how much.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_p01_item_stays_listed_until_exported_and_settled(app, hw, monkeypatch):
    w = hw
    ent_id, pid = _provider_due_jan5(app, w, monkeypatch)
    assert [r["lifecycle"] for r in rows_for(outstanding(w), w.staff_a)] == ["owed"]
    approve(w, pid)
    assert [r["lifecycle"] for r in rows_for(outstanding(w), w.staff_a)] == ["approved"]
    assert settle(w, ent_id).status_code == 400                    # nothing exported yet to settle
    close(w, pid)
    assert [r["lifecycle"] for r in rows_for(outstanding(w), w.staff_a)] == ["closed_not_exported"]
    export(w, pid)
    row, = rows_for(outstanding(w), w.staff_a)
    assert (row["lifecycle"], row["export_version"], row["obligation_id"]) == ("exported", 1, f"{ent_id}:holiday")
    assert settle(w, ent_id, who=w.manager_a).status_code == 403   # owners and GMs confirm settlement
    r = settle(w, ent_id)
    assert r.status_code == 200, r.get_json()
    assert rows_for(outstanding(w), w.staff_a) == []               # settled: off the due list
    done, = rows_for(outstanding(w, include="settled"), w.staff_a)
    assert (done["lifecycle"], done["settlement"]["reference"], done["settlement"]["export_version"]) == \
        ("settled", "PROV-PAID-1", 1)


def test_p01_reexport_after_reopen_is_a_numbered_replacement_never_a_second_payment(app, hw, monkeypatch):
    w = hw
    ent_id, pid = _provider_due_jan5(app, w, monkeypatch)
    approve(w, pid)
    close(w, pid)
    v1 = export(w, pid)
    assert export(w, pid) == v1                                    # same bytes, same version
    r = settle(w, ent_id)
    assert r.status_code == 200, r.get_json()
    r = w.client.post(f"/compliance/pay-periods/{pid}/reopen", json={"reason": "correction test"},
                      headers=w.headers(w.owner_a))
    assert r.status_code == 200, r.get_json()
    assert w.client.post(f"/compliance/pay-periods/{pid}/unapprove", json={"user_id": w.staff_a},
                         headers=w.headers(w.owner_a)).status_code == 200
    # The settled part was paid by the provider: it is never offered for payment again as new.
    done, = rows_for(outstanding(w, include="settled"), w.staff_a)
    assert done["lifecycle"] == "settled"
    approve(w, pid)
    close(w, pid)
    assert export(w, pid) == v1                                    # nothing changed: the same file again
    reopen = w.client.post(f"/compliance/pay-periods/{pid}/reopen", json={"reason": "re-approve later"},
                           headers=w.headers(w.owner_a))
    assert reopen.status_code == 200
    assert w.client.post(f"/compliance/pay-periods/{pid}/unapprove", json={"user_id": w.staff_a},
                         headers=w.headers(w.owner_a)).status_code == 200
    at(monkeypatch, date(2027, 1, 13))                             # approved again a day later
    approve(w, pid)
    close(w, pid)
    v2 = export(w, pid)
    row = csv_row(v2, w.staff_a)
    assert (row["export_version"], row["replaces_version"], row["change_vs_previous_export"]) == ("2", "1", "0.00")
    assert csv_row(v1, w.staff_a)["export_version"] == "1"
    assert export(w, pid) == v2                                    # repeating the export is not a version 3
    done, = rows_for(outstanding(w, include="settled"), w.staff_a)
    assert done["lifecycle"] == "settled"                          # same amount in the replacement


# ═════════════════════════════════════════════════════════════════════════════════════════════
# P02. The inventory includes unscheduled, planned and future obligations, apart from due-now.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_p02_unscheduled_substitute_past_its_deadline_is_listed_and_overdue(app, hw, monkeypatch):
    w = hw
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **NON_WORKING)                               # substitute owed, no date set
    others_decided(app, w, NYD)
    at(monkeypatch, date(2027, 4, 5))                              # after the 3-month limit (Apr 1)
    row, = rows_for(outstanding(w), w.staff_a, "substitute")
    assert (row["lifecycle"], row["deadline"], row["overdue"]) == ("unscheduled", "2027-04-01", True)


def test_p02_future_substitute_is_listed_but_not_due_now(app, hw, monkeypatch):
    w = hw
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **NON_WORKING)
    others_decided(app, w, NYD)
    at(monkeypatch, date(2027, 1, 12))
    assert put(w, f"/compliance/holidays/{ent_id}/substitute",
               {"substitute_date": "2027-02-15", "statement_given_on": "2026-12-20"}, who=w.owner_a).status_code == 200
    out = outstanding(w)
    row, = rows_for(out, w.staff_a, "substitute")
    assert (row["lifecycle"], row["due_date"], row["due_now"]) == ("scheduled", "2027-02-15", False)
    assert out["total_due_now"] == "0.00"


# ═════════════════════════════════════════════════════════════════════════════════════════════
# P03. The first query on a store finds a year-old holiday nobody ever opened.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_p03_first_query_finds_a_367_day_old_holiday_with_no_row(app, hw, monkeypatch):
    w = hw
    at(monkeypatch, NYD + timedelta(days=367))
    out = outstanding(w, as_of=(NYD + timedelta(days=367)).isoformat())
    hits = [r for r in rows_for(out, w.staff_a) if r["holiday_date"] == NYD.isoformat()]
    assert hits and hits[0]["lifecycle"] == "needs_decision", "a never-opened holiday is missing"
    assert out["inventory"]["complete"] is True and out["inventory"]["checked_from"] <= "2027-01-01"


# ═════════════════════════════════════════════════════════════════════════════════════════════
# P04. Dates: original pay date, current target and a deadline kept apart; overdue by deadline.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_p04_open_period_past_its_pay_run_is_overdue_without_any_close(app, hw, monkeypatch):
    w = hw
    _provider_due_jan5(app, w, monkeypatch, when=date(2027, 1, 25))
    row, = rows_for(outstanding(w), w.staff_a)
    assert (row["carried"], row["deadline"], row["overdue"]) == (False, "2027-01-10", True)


def test_p04_moving_the_pay_date_keeps_the_original(app, hw, monkeypatch):
    w = hw
    ent_id, _ = _provider_due_jan5(app, w, monkeypatch)
    assert provider(w, ent_id, "2027-01-20").status_code == 200
    row, = rows_for(outstanding(w), w.staff_a)
    assert (row["original_pay_date"], row["due_date"]) == ("2027-01-05", "2027-01-20")


def test_p04_termination_deadline_is_the_later_of_seven_days_and_the_pay_run(app, hw, monkeypatch):
    w = hw
    _terminated_payout(app, w, monkeypatch)                        # ends Wed Jan 6 in the Jan 4-10 week
    row, = rows_for(outstanding(w), w.staff_a, "substitute")
    assert (row["due_date"], row["deadline"]) == ("2027-01-06", "2027-01-13")


# ═════════════════════════════════════════════════════════════════════════════════════════════
# P05. A manager can't clear, move or change an obligation an owner recorded for a closed period.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def _owner_adjustment_in_closed_week(app, w, monkeypatch):
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, room_and_board=True)
    others_decided(app, w, NYD)
    at(monkeypatch, date(2027, 1, 12))
    pid = period_id(app, w, date(2027, 1, 4))
    close(w, pid)                                                  # empty week, closed
    assert provider(w, ent_id, "2027-01-05").status_code == 200    # owner's late adjustment
    return ent_id


@pytest.mark.parametrize("body", [{"amount": ""}, {"pay_date": "2027-01-20"}, {"amount": "99.00"}],
                         ids=["clear", "move_to_open", "change_amount"])
def test_p05_manager_cant_clear_move_or_change_an_owner_late_adjustment(app, hw, monkeypatch, body):
    w = hw
    ent_id = _owner_adjustment_in_closed_week(app, w, monkeypatch)
    full = {"amount": AMOUNT, "reference": "PROV-J1", "pay_date": "2027-01-05", **body}
    r = put(w, f"/compliance/holidays/{ent_id}/external", full, who=w.manager_a)
    assert r.status_code == 403, r.get_json()
    e = w.client.get(f"/compliance/holidays/{ent_id}", headers=w.headers(w.owner_a)).get_json()
    assert (e["external"]["amount"], e["external"]["pay_date"]) == (AMOUNT, "2027-01-05")   # unchanged


def test_p05_owner_correction_of_a_closed_period_adjustment_needs_a_reason(app, hw, monkeypatch):
    w = hw
    ent_id = _owner_adjustment_in_closed_week(app, w, monkeypatch)
    r = provider(w, ent_id, "2027-01-20")
    assert r.status_code == 400 and "reason" in r.get_json()["error"].lower(), r.get_json()
    r = provider(w, ent_id, "2027-01-20", reason="Provider moved the payment to the next run")
    assert r.status_code == 200, r.get_json()
    last = r.get_json()["history"][-1]
    assert (last["before"]["pay_date"], last["reason"]) == ("2027-01-05", "Provider moved the payment to the next run")


@pytest.mark.parametrize("new", [None, "2027-01-20"], ids=["clear", "move_away"])
def test_p05_manager_cant_clear_or_move_a_substitute_out_of_a_closed_period(app, hw, monkeypatch, new):
    w = hw
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **NON_WORKING)
    others_decided(app, w, NYD)
    at(monkeypatch, date(2027, 1, 12))
    close(w, period_id(app, w, date(2027, 1, 4)))
    assert put(w, f"/compliance/holidays/{ent_id}/substitute", {"substitute_date": "2027-01-05",
               "statement_given_on": "2026-12-20"}, who=w.owner_a).status_code == 200
    r = put(w, f"/compliance/holidays/{ent_id}/substitute", {"substitute_date": new}, who=w.manager_a)
    assert r.status_code == 403, r.get_json()


# ═════════════════════════════════════════════════════════════════════════════════════════════
# P06. Routing and hours-treatment questions block the period that actually pays the amount.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_p06_carried_provider_amount_needs_pay_store_and_hours_treatment_where_paid(app, hw, monkeypatch):
    w = hw
    from tests.test_m71_review import second_store_job
    from tests.test_public_holidays import entry, t
    second_store_job(app, w)                                       # two stores, no primary payroll store
    entry(app, w.staff_a, t(NYD, 9), t(NYD, 17), shift_loc=w.loc_a, w=w)      # worked the holiday
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, room_and_board=True)
    others_decided(app, w, NYD)
    at(monkeypatch, date(2027, 1, 12))
    close(w, period_id(app, w, date(2027, 1, 4)))                  # empty week closed
    assert provider(w, ent_id, "2027-01-05").status_code == 200   # carried into Jan 11-17
    at(monkeypatch, date(2027, 1, 19))
    pid, ts = sheet(w, date(2027, 1, 11))
    assert [p["carried_from"] for i in ts["holidays"] for p in i["payable"]] == ["2027-01-05"]
    text = " | ".join(ts["approval_blockers"])
    assert "primary payroll store" in text and "hours worked on the holiday" in text, ts["approval_blockers"]
    approve(w, pid, expect=400)


# ═════════════════════════════════════════════════════════════════════════════════════════════
# P07. A rehire doesn't erase a termination payout; substitute deadlines use the store's date.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_p07_rehire_after_termination_keeps_the_payout_due_on_the_end_date(app, hw, monkeypatch):
    w = hw
    ent_id, pid = _terminated_payout(app, w, monkeypatch)          # ended Jan 6, payout $166.40
    with app.app_context():
        old = Employment.query.filter_by(user_id=w.staff_a, location_id=w.loc_a).first()
        db.session.add(Employment(user_id=w.staff_a, comp_id=old.comp_id, location_id=w.loc_a, role_id=old.role_id,
                                  status="active", hourly_rate=old.hourly_rate, start_date=date(2027, 1, 20)))
        db.session.commit()                                        # rehired on a new job record
    at(monkeypatch, date(2027, 1, 25))
    e = w.client.get(f"/compliance/holidays/{ent_id}", headers=w.headers(w.owner_a)).get_json()
    sub = e["substitute_component"]
    assert (sub.get("termination"), sub.get("pay_date"), sub.get("holiday_pay")) == (True, "2027-01-06", "166.40")


def test_p07_substitute_deadline_uses_the_store_date_not_utc(app, hw, monkeypatch):
    w = hw
    ent_id = ent(app, w, NYD)
    decide(w, ent_id, **NON_WORKING)                               # substitute owed by Apr 1
    # Apr 1, 22:00 in Toronto is already Apr 2 in UTC: the store still has until midnight.
    monkeypatch.setattr(tzu, "utc_now", lambda: datetime(2027, 4, 2, 2, tzinfo=UTC))
    e = w.client.get(f"/compliance/holidays/{ent_id}", headers=w.headers(w.owner_a)).get_json()
    assert not [a for a in e["substitute_component"]["actions"] if a.startswith("Schedule the substitute day")]
    monkeypatch.setattr(tzu, "utc_now", lambda: datetime(2027, 4, 2, 5, tzinfo=UTC))   # Apr 2, 01:00 Toronto
    e = w.client.get(f"/compliance/holidays/{ent_id}", headers=w.headers(w.owner_a)).get_json()
    assert [a for a in e["substitute_component"]["actions"] if a.startswith("Schedule the substitute day")]


# ═════════════════════════════════════════════════════════════════════════════════════════════
# P09. Close compares each holiday payment, not only totals: a swap of equal value is caught.
# ═════════════════════════════════════════════════════════════════════════════════════════════

def test_p09_close_refuses_an_equal_value_swap_of_holiday_components(app, hw, monkeypatch):
    w = hw
    ent_id, pid = _provider_due_jan5(app, w, monkeypatch)
    approve(w, pid)
    real = PayPeriodService.build_timesheet

    def swapped(self, p, user_id, approving=False):
        s = real(self, p, user_id, approving)
        for it in s["holidays"]:
            for pay in it["payable"]:
                if pay.get("obligation_id") == f"{ent_id}:holiday":
                    pay["obligation_id"] = f"{ent_id}:substitute"    # same amount, another obligation
        return s
    monkeypatch.setattr(PayPeriodService, "build_timesheet", swapped)
    r = w.client.post(f"/compliance/pay-periods/{pid}/close", headers=w.headers(w.owner_a))
    assert r.status_code == 400 and "holiday payments approved" in r.get_json()["error"], r.get_json()
    monkeypatch.setattr(PayPeriodService, "build_timesheet", real)
    close(w, pid)                                                  # positive control: unchanged closes
