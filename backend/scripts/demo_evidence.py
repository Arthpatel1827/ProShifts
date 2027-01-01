"""Evidence fixture for the demo business: one overdue provider holiday payment (synthetic only).

    PROSHIFTS_DISPOSABLE_DB=<database name> python -m scripts.demo_evidence

What it does, in the Demo Cafe's Main Street store only (dates relative to today, so it works
whenever the demo was seeded; with the Dec 31, 2026 demo they are Christmas Day and Dec 26):
  1. Picks the latest Ontario public holiday 10 to 85 days before today (inside the demo's 90-day
     hiring window) and a pay date the day after it.
  2. Marks the pay period containing that pay date, and the one before it, closed (fixture
     shortcut: the real close path needs every timesheet approved; these demo weeks have none).
  3. As the demo owner, records a payroll-provider amount of $171.25 for Casey Morgan's holiday
     with that pay date, inside the closed week.
ProShifts must then keep it outstanding and overdue, and carry it into the first open period.

Safety (independent review Jan 1, 2027, P10). It refuses, before any write, unless ALL hold:
  - PROSHIFTS_DISPOSABLE_DB names exactly the database it is connected to, and that name contains
    "demo", "test" or "smoke" (a disposable database marker the operator must set on purpose);
  - every user email in the database is at a reserved domain (*.test, example.com/.org/.net),
    so no real person's data can be touched;
  - the demo company (hello@demo-cafe.example.test) and its Main Street store exist.
It never picks "the first location": every write is scoped to that company's store.
"""
from __future__ import annotations

import os
import re
import sys
from datetime import datetime, timedelta

RESERVED = re.compile(r"@([a-z0-9-]+\.)*(test|example\.(com|org|net))$", re.IGNORECASE)
DEMO_COMPANY_EMAIL = "hello@demo-cafe.example.test"
MARKER = re.compile(r"(demo|test|smoke)", re.IGNORECASE)


class Refused(SystemExit):
    def __init__(self, why):
        super().__init__(f"demo_evidence refused: {why}")


def check_target(db, models, env=os.environ):
    """All safety checks; returns (company, location, owner) or raises Refused. Reads only."""
    name = db.engine.url.database or ""
    declared = env.get("PROSHIFTS_DISPOSABLE_DB", "")
    if not declared:
        raise Refused("PROSHIFTS_DISPOSABLE_DB is not set")
    if declared != name:
        raise Refused("PROSHIFTS_DISPOSABLE_DB does not match the connected database")
    if not MARKER.search(name):
        raise Refused("the connected database name has no disposable marker (demo, test or smoke)")
    real = [u.user_email for u in models.AppUser.query.all() if u.user_email and not RESERVED.search(u.user_email)]
    if real:
        raise Refused(f"{len(real)} user(s) have non-reserved email domains; this is not a synthetic database")
    comp = models.Company.query.filter_by(comp_email=DEMO_COMPANY_EMAIL).first()
    if not comp:
        raise Refused("the demo company is not in this database")
    loc = models.Location.query.filter_by(comp_id=comp.comp_id, loc_name="Demo Cafe - Main Street").first()
    if not loc:
        raise Refused("the demo Main Street store is missing")
    owner = next((e.user for e in models.Employment.query.filter_by(location_id=loc.loc_id, status="active").all()
                  if e.role and e.role.name.lower() == "owner"), None)
    if not owner:
        raise Refused("the demo store has no owner")
    return comp, loc, owner


def run(env=os.environ):
    from app import app
    import models
    from extensions import db
    from services.holiday_service import HolidayService
    from rules.holidays import holidays_between
    from services.pay_period_service import PayPeriodService
    from utils import timezones as tzu

    with app.app_context():
        comp, loc, owner = check_target(db, models, env)          # nothing is written before this
        today = tzu.local_today(tzu.location_tz_by_id(loc.loc_id))
        holiday = max(h for h, _ in holidays_between(today - timedelta(days=85), today - timedelta(days=10)))
        pay_date = holiday + timedelta(days=1)
        svc = PayPeriodService()
        closed, p = [], svc.period_for(loc.loc_id, pay_date)
        for p in (svc.period_for(loc.loc_id, p.start_date - timedelta(days=1)), p):
            p.status, p.closed_by, p.closed_at = "closed", owner.user_id, datetime.utcnow()
            closed.append(f"{p.start_date}..{p.end_date}")
        db.session.commit()
        casey = next(u for u in models.AppUser.query.all() if (u.display_name or "").startswith("Casey")
                     and models.Employment.query.filter_by(user_id=u.user_id, comp_id=comp.comp_id).first())
        hs = HolidayService()
        ent = hs.ensure(comp.comp_id, casey.user_id, holiday)
        hs.resolve_external(caller_user_id=owner.user_id, ent_id=ent.ent_id,
                            data={"amount": "171.25", "reference": "PROV-DEMO-1", "pay_date": pay_date.isoformat()})
        out = hs.outstanding(caller_user_id=owner.user_id, location_id=loc.loc_id)
        row = next(r for r in out["outstanding"] if r["ent_id"] == ent.ent_id and r["part"] == "holiday")
        print({"holiday": holiday.isoformat(), "closed_periods": closed, **{k: row[k] for k in ("obligation_id", "lifecycle", "amount", "due_date",
                                                                  "deadline", "overdue", "carried_from",
                                                                  "pays_in_period")}})


if __name__ == "__main__":
    try:
        run()
    except Refused as e:
        print(e, file=sys.stderr)
        raise
