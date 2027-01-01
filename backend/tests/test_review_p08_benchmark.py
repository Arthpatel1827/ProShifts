"""Review Jan 1, 2027 (P08): how the outstanding list and a pay-period close scale with history.

Not part of the normal suite (it takes minutes). Run with:
    PROSHIFTS_BENCH=1 pytest tests/test_review_p08_benchmark.py -s
It prints, for 20 synthetic employees with 1, 3 and 5 years of holidays at one store: the number
of holiday rows, SQL statements and seconds for the first (reconciling) outstanding call, a
second call, and building one pay period's timesheets. It checks the totals agree between calls.
"""
import os
import time
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from extensions import db
from models import Employment, HolidayEntitlement, LaborPolicy
from services.holiday_service import HolidayService
from services.pay_period_service import PayPeriodService
from utils import timezones as tzu
from tests.test_public_holidays import hw  # noqa: F401  # noqa: F401  (pytest fixture)

pytestmark = pytest.mark.skipif(not os.environ.get("PROSHIFTS_BENCH"), reason="benchmark: set PROSHIFTS_BENCH=1")
EMPLOYEES = 20
AS_OF = date(2027, 1, 20)


class Counter:
    def __init__(self):
        self.n = 0

    def __call__(self, *a, **k):
        self.n += 1


@pytest.mark.parametrize("years", [1, 3, 5])
def test_p08_outstanding_and_close_at_scale(app, hw, monkeypatch, years):
    w = hw
    monkeypatch.setattr(tzu, "utc_now", lambda: datetime(2027, 1, 20, 22, tzinfo=timezone.utc))
    with app.app_context():
        start = AS_OF - timedelta(days=365 * years)
        for e in Employment.query.all():
            e.start_date = start
        for i in range(EMPLOYEES):
            w._user(f"bench{i}@a.test", f"Bench {i}", w.comp_a, w.loc_a, w.role_barista, rate=20)
        for e in Employment.query.all():          # new jobs default to today's start date
            e.start_date = start
        LaborPolicy.query.get(w.loc_a).holiday_history_start = None
        db.session.commit()
        hs, pps = HolidayService(), PayPeriodService()
        results = {}
        for label in ("first outstanding (reconciles)", "second outstanding"):
            c = Counter()
            event.listen(db.engine, "before_cursor_execute", c)
            t0 = time.perf_counter()
            out = hs.outstanding(caller_user_id=w.owner_a, location_id=w.loc_a, as_of=AS_OF)
            dt = time.perf_counter() - t0
            event.remove(db.engine, "before_cursor_execute", c)
            results[label] = (c.n, dt, len(out["outstanding"]), out["total_owed"])
        p = pps.period_for(w.loc_a, date(2027, 1, 11))
        c = Counter()
        event.listen(db.engine, "before_cursor_execute", c)
        t0 = time.perf_counter()
        sheets = [pps.build_timesheet(p, uid) for uid in pps._people(p)]
        dt = time.perf_counter() - t0
        event.remove(db.engine, "before_cursor_execute", c)
        results["build every timesheet of one period (as close does)"] = (c.n, dt, len(sheets), None)
        rows = HolidayEntitlement.query.filter_by(pay_location_id=w.loc_a).count()
        from sqlalchemy import func
        per = dict(db.session.query(HolidayEntitlement.holiday_date, func.count()).filter_by(
            pay_location_id=w.loc_a).group_by(HolidayEntitlement.holiday_date).all())
        print(f"\n[P08] rows per holiday: {sorted((str(k), v) for k, v in per.items())}")
        print(f"\n[P08] {years} year(s), {EMPLOYEES + 4} covered people, {rows} holiday rows")
        for k, (n, dt, count, tot) in results.items():
            print(f"[P08]   {k}: {n} SQL statements, {dt:.2f} s, {count} rows" + (f", total_owed {tot}" if tot else ""))
        a, b = results["first outstanding (reconciles)"], results["second outstanding"]
        assert (a[2], a[3]) == (b[2], b[3])                     # same ids and totals on both calls
