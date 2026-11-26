"""Local-development data tool: erase the database, then load a clearly labelled demo business.

    docker compose run --rm api python -m scripts.dev_data fresh      # erase, then load demo data
    docker compose run --rm api python -m scripts.dev_data reset      # erase only (empty app, sign up yourself)
    docker compose run --rm api python -m scripts.dev_data seed       # demo data into an EMPTY database

Outside Docker, from backend/ with the same .env the server uses:  python -m scripts.dev_data fresh

Safety:
  * Never runs by itself: not in migrations, not at server start, not in the web or mobile app.
  * `reset` lists what will be lost and only continues if you type the database name.
  * `seed` refuses to touch a database that already has a company or an account.
  * The demo password is typed at a hidden prompt, used for every demo account, and never
    printed, logged or stored anywhere but as a password hash.

The demo business ("Demo Cafe") goes through the same services the app uses (the owner
sign-up wizard, shift creation, publishing, #general channel setup), so it behaves exactly like
data entered by hand. Staff use reserved example.test addresses, which can never be a real
mailbox. The owner account uses YOUR email so password reset and the log-in flow can be tried
with a real address.
"""
import argparse
import getpass
import re
import sys
from datetime import datetime, timedelta, timezone

MIN_PASSWORD = 8
DEMO_DOMAIN = "example.test"          # reserved (RFC 2606): no real mailbox can exist here
DEMO_TIMEZONE = "America/New_York"

# name, role, hourly rate, type, max hours/week, shift start, shift end, days (0=Mon .. 6=Sun)
# The owner's own account is separate; these are the people the owner schedules.
STAFF = [
    ("Jordan Lee",     "Manager",    32.00, "full_time", 40, "08:00", "16:00", [0, 1, 2, 3, 4]),
    ("Casey Morgan",   "Supervisor", 26.00, "full_time", 40, "14:00", "22:00", [1, 2, 3, 4, 5]),
    ("Riley Chen",     "Barista",    19.50, "full_time", 40, "07:00", "15:00", [0, 1, 2, 4]),
    ("Taylor Brooks",  "Barista",    19.00, "part_time", 30, "11:00", "19:00", [2, 3, 5, 6]),
    ("Jamie Nguyen",   "Barista",    18.50, "part_time", 24, "15:00", "21:00", [0, 3, 4]),
    ("Alex Rivera",    "Cashier",    18.00, "part_time", 30, "07:00", "15:00", [3, 4, 5, 6]),
    ("Drew Carter",    "Cashier",    18.00, "part_time", 24, "11:00", "19:00", [0, 1, 2]),
    ("Morgan Diaz",    "Cook",       22.00, "full_time", 40, "09:00", "17:00", [1, 2, 3, 4, 5]),
]
DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
SYSTEM_ROLES = {"Owner", "Manager", "Supervisor", "Staff"}   # created by the sign-up wizard


def _break_minutes(start, end):
    """A 30-minute break on shifts of seven hours or more, none on short ones."""
    hours = (int(end[:2]) * 60 + int(end[3:]) - int(start[:2]) * 60 - int(start[3:])) / 60
    return 30 if hours >= 7 else 0


def staff_email(name):
    return f"{name.lower().replace(' ', '.')}@{DEMO_DOMAIN}"


def valid_email(value):
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value or ""))


# ── Erase ─────────────────────────────────────────────────────────────────────
def describe_contents():
    """What an erase would destroy, in the app's own terms."""
    from models import AppUser, Company, Shift, TimeEntry
    return {
        "companies": Company.query.count(),
        "accounts": AppUser.query.count(),
        "shifts": Shift.query.count(),
        "time entries": TimeEntry.query.count(),
    }


def wipe_all():
    """Empty every application table. The schema and alembic_version are left alone.

    Identity counters are NOT reset: ids keep growing, so a sign-in token still saved on a
    phone for an erased account can never match a brand-new account that reuses its id."""
    from extensions import db
    tables = ", ".join(f'"{t.name}"' for t in db.metadata.sorted_tables)
    db.session.remove()
    db.session.execute(db.text(f"TRUNCATE {tables} CASCADE"))
    db.session.commit()


def confirm_wipe(db_name, ask=None):
    ask = ask or input
    return ask(f"Type the database name ({db_name}) to erase everything in it: ").strip() == db_name


# ── Demo business ─────────────────────────────────────────────────────────────
def seed_demo(owner_email, password, owner_name="Demo Owner", today=None, now=None):
    """Create the demo business in an empty database. Returns a summary dict (no secrets).

    `today` and `now` exist so tests can pin the moment; by default both are the real present."""
    from extensions import db
    from models import (AppUser, BreakEntry, Company, Employment, Role, Shift, ShiftAssignment,
                        TimeEntry)
    from services.availability_service import AvailabilityService
    from services.messaging_service import MessagingService
    from services.registration_service import RegistrationService
    from services.shift_service import ShiftService
    from utils import timezones as tzu
    from utils.security import hash_password

    owner_email = (owner_email or "").strip().lower()
    if not valid_email(owner_email):
        raise ValueError("Enter a valid email address for the owner account.")
    if len(password or "") < MIN_PASSWORD:
        raise ValueError(f"The demo password needs at least {MIN_PASSWORD} characters.")
    if Company.query.count() or AppUser.query.count():
        raise RuntimeError("The database already has data. Run `reset` first (or use `fresh`) "
                           "— demo data is only ever loaded into an empty database.")

    # 1. Owner, company, location and the system roles: the app's own sign-up wizard. It opens
    #    its own transaction, so end the one the checks above started.
    db.session.rollback()
    comp, loc, owner = RegistrationService().register_wizard({
        "owner": {"username": owner_name, "email": owner_email,
                  "password": password, "confirm_password": password},
        "company": {"name": "Demo Cafe", "email": f"hello@demo-cafe.{DEMO_DOMAIN}",
                    "address": "1 Demo Street", "city": "Demo City",
                    "country": "Demo Country", "postal_code": "00000"},
        "location": {"name": "Demo Cafe - Main Street", "address": "1 Demo Street",
                     "postal_code": "00000", "timezone": DEMO_TIMEZONE},
    })
    comp_id, loc_id, owner_id = comp.comp_id, loc.loc_id, owner.user_id
    # Email is off in development, so nobody can click a verification link: mark both verified.
    owner.display_name = owner_name
    owner.is_verified = True
    comp.is_verified = True
    db.session.commit()

    # 2. Staff: verified accounts, one employment each, custom roles where needed.
    roles = {r.name: r for r in Role.query.filter_by(location_id=loc_id).all()}
    people = {}
    for name, role_name, rate, emp_type, max_hours, *_ in STAFF:
        if role_name not in roles:
            roles[role_name] = Role(name=role_name, location_id=loc_id, is_system=False,
                                    created_by=owner_id)
            db.session.add(roles[role_name])
            db.session.flush()
        user = AppUser(username=staff_email(name), user_email=staff_email(name),
                       user_password=hash_password(password), is_verified=True, display_name=name)
        db.session.add(user)
        db.session.flush()
        emp = Employment(user_id=user.user_id, comp_id=comp_id, location_id=loc_id,
                         role_id=roles[role_name].role_id, status="active",
                         hourly_rate=rate, employment_type=emp_type, max_hours_week=max_hours)
        db.session.add(emp)
        db.session.flush()
        people[name] = (user.user_id, emp.emp_id, roles[role_name].role_id)
    db.session.commit()

    # 3. #general and one channel per role, exactly as the app creates them.
    MessagingService().setup_location_channels(loc_id, created_by=owner_id)

    # 4. Availability: each person can work their own days, an hour either side of their shift.
    avail = AvailabilityService()
    for name, _role, _rate, _type, _max, start, end, days in STAFF:
        _uid, emp_id, _rid = people[name]
        lo = f"{max(int(start[:2]) - 1, 0):02d}:{start[3:]}"
        hi = f"{min(int(end[:2]) + 1, 23):02d}:{end[3:]}"
        for d in days:
            avail.create_availability(caller_user_id=people[name][0], emp_id=emp_id,
                                      day_of_week=DAY_NAMES[d], start_time_str=lo, end_time_str=hi)

    # 5. Three weeks of shifts the way the schedule screen builds them (one row per person per
    #    pattern): last week (worked), this week and next week (published).
    tz = tzu.location_tz_by_id(loc_id)
    this_monday = tzu.week_monday(today or tzu.local_today(tz))
    shifts_service = ShiftService()
    skipped = []
    for offset in (-1, 0, 1):
        monday = this_monday + timedelta(weeks=offset)
        rows = [{"role_id": people[n][2], "user_id": people[n][0], "start_time": start,
                 "end_time": end, "days": days, "break_minutes": _break_minutes(start, end)}
                for n, _r, _rt, _t, _m, start, end, days in STAFF]
        result = shifts_service.bulk_create_week(caller_user_id=owner_id, location_id=loc_id,
                                                 week_start=monday.isoformat(), rows=rows)
        skipped += result.get("skipped", []) if isinstance(result, dict) else []
        if offset >= 0:
            shifts_service.publish_week(caller_user_id=owner_id, location_id=loc_id,
                                        week_start=monday.isoformat())
        else:
            # History: published without a "schedule published" notification for a week that is over.
            Shift.query.filter_by(location_id=loc_id, status="draft").update(
                {"status": "published", "published_at": datetime.now(timezone.utc).replace(tzinfo=None)})
            db.session.commit()

    # 6. Worked time, so nobody shows as a no-show: every shift that has already ended gets an
    #    in/out within a few minutes of the schedule (the scheduled break taken in the middle),
    #    and every shift under way right now has someone clocked in and still working.
    now = now or datetime.now(timezone.utc)
    worked = on_the_clock = 0
    for shift in Shift.query.filter(Shift.location_id == loc_id, Shift.start_time <= now).all():
        for a in ShiftAssignment.query.filter_by(shift_id=shift.shift_id).all():
            late = a.user_id % 4                                      # 0-3 minutes late
            c_in = shift.start_time + timedelta(minutes=late)
            if shift.end_time >= now:
                db.session.add(TimeEntry(user_id=a.user_id, shift_id=shift.shift_id, clock_in=c_in))
                on_the_clock += 1
                continue
            c_out = shift.end_time + timedelta(minutes=a.user_id % 6)  # 0-5 minutes over
            brk = shift.break_minutes
            entry = TimeEntry(user_id=a.user_id, shift_id=shift.shift_id, clock_in=c_in,
                              clock_out=c_out,
                              total_minutes=int((c_out - c_in).total_seconds() / 60) - brk)
            db.session.add(entry)
            db.session.flush()
            if brk:
                b_start = c_in + (c_out - c_in) / 2
                db.session.add(BreakEntry(entry_id=entry.entry_id, break_start=b_start,
                                          break_end=b_start + timedelta(minutes=brk),
                                          duration_minutes=brk))
            worked += 1
    db.session.commit()

    return {
        "company": comp.comp_name, "location": loc.loc_name, "timezone": DEMO_TIMEZONE,
        "owner_email": owner_email, "staff_emails": [staff_email(s[0]) for s in STAFF],
        "weeks": [(this_monday + timedelta(weeks=o)).isoformat() for o in (-1, 0, 1)],
        "shifts": Shift.query.filter_by(location_id=loc_id).count(),
        "time_entries": worked, "on_the_clock": on_the_clock, "skipped": skipped,
    }


# ── Command line ──────────────────────────────────────────────────────────────
def _ask_password():
    while True:
        first = getpass.getpass(f"Password for ALL demo accounts, min {MIN_PASSWORD} characters (hidden): ")
        if len(first) < MIN_PASSWORD:
            print(f"Too short: use at least {MIN_PASSWORD} characters.")
            continue
        if getpass.getpass("Type it again: ") != first:
            print("They didn't match.")
            continue
        return first


def main(argv=None):
    parser = argparse.ArgumentParser(prog="scripts.dev_data", description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=["reset", "seed", "fresh"])
    parser.add_argument("--owner-email", help="email for the owner account (asked if omitted)")
    parser.add_argument("--owner-name", default="Demo Owner")
    args = parser.parse_args(argv)

    from app import app
    from extensions import db
    with app.app_context():
        url = db.engine.url
        if args.command in ("reset", "fresh"):
            counts = describe_contents()
            print(f"Database '{url.database}' on '{url.host or 'local socket'}' currently holds: "
                  + ", ".join(f"{n} {k}" for k, n in counts.items()) + ".")
            if not confirm_wipe(url.database):
                print("Nothing was changed.")
                return 1
            wipe_all()
            print("Erased. The tables are empty.")
        if args.command in ("seed", "fresh"):
            email = args.owner_email or input("Your email (becomes the owner account): ").strip()
            if not valid_email(email):
                print("That doesn't look like an email address. Nothing was loaded.")
                return 1
            password = _ask_password()
            try:
                info = seed_demo(email, password, owner_name=args.owner_name)
            except (ValueError, RuntimeError) as e:
                print(f"Nothing was loaded: {e}")
                return 1
            print(f"\nLoaded {info['company']} ({info['location']}, {info['timezone']}): "
                  f"{info['shifts']} shifts over weeks starting {', '.join(info['weeks'])}, "
                  f"{info['time_entries']} worked time entries for finished shifts, "
                  f"{info['on_the_clock']} people on the clock right now.")
            print(f"Owner:  {info['owner_email']}")
            print("Staff:  " + ", ".join(info["staff_emails"]))
            print("Every demo account uses the password you just typed.")
            if info["skipped"]:
                print(f"Note: {len(info['skipped'])} shift rows were skipped by the schedule rules.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
