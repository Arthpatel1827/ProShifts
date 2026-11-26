# services/kiosk_service.py
"""
Punch-in tablet ("kiosk") and personal 4-digit clock-in PINs.

PINs
  - Stored as HMAC-SHA256(KIOSK_PIN_SECRET, "<company>:<pin>"), never the PIN. With only
    10,000 possible PINs a plain hash would be reversible from a database copy; the
    server-side key prevents that. The same PIN in two companies hashes differently.
    KIOSK_PIN_SECRET is its own secret (not the JWT one) and is required: without it the
    PIN features answer 503 KIOSK_NOT_CONFIGURED instead of hashing with something weaker.
  - Unique within a company, so a PIN identifies one person at the tablet.
  - Also kept encrypted (Fernet; the key is derived from KIOSK_PIN_SECRET, separate from the
    hash key) so the employee can see their own PIN in the app. Returned only to that
    employee, never to managers, never logged. PINs set before this have no encrypted copy.

Tablets
  - A manager sets a device up for a location; it gets a random token (stored hashed).
  - Every punch is rate limited per device, and a device locks for a few minutes after
    repeated wrong PINs. Wrong PINs, PINs from another company or location, and inactive
    staff all get the same "Invalid PIN." so nothing can be learned by guessing.
  - Punches go through TimeEntryService (scheduled-shift and clock-in window rules,
    manager-only mode, break limits); the tablet itself stands in for phone GPS.
"""
import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta

from flask import current_app

from extensions import db
from models import (BreakEntry, Employment, KioskDevice, KioskSetupCode, Location, Shift,
                    ShiftAssignment, TimeEntry)
from services.time_entry_service import TimeEntryService
from utils import timezones as tzu

log = logging.getLogger("proshifts.audit")
time_svc = TimeEntryService()

INVALID_PIN = "Invalid PIN."
MAX_FAILS = 5
LOCK_MINUTES = 5
# Trivial PINs everyone tries first.
WEAK_PINS = {"0000", "1111", "2222", "3333", "4444", "5555", "6666", "7777", "8888", "9999",
             "1234", "4321", "0123", "2345", "3456", "4567", "5678", "6789", "9876", "1212", "1122", "0007"}


class KioskLocked(PermissionError):
    pass


class KioskNotConfigured(RuntimeError):
    """KIOSK_PIN_SECRET is missing or unusable. Says what to fix; never the value."""
    code = "KIOSK_NOT_CONFIGURED"


MIN_SECRET_LEN = 32


def kiosk_secret_problem(secret) -> str | None:
    if not secret:
        return "KIOSK_PIN_SECRET is not set"
    if secret.startswith("replace-with") or len(secret) < MIN_SECRET_LEN:
        return f"KIOSK_PIN_SECRET must be a random value of {MIN_SECRET_LEN}+ characters"
    if secret == current_app.config.get("JWT_SECRET_KEY"):
        return "KIOSK_PIN_SECRET must be different from JWT_SECRET_KEY"
    return None


def kiosk_secret() -> bytes:
    secret = current_app.config.get("KIOSK_PIN_SECRET")
    problem = kiosk_secret_problem(secret)
    if problem:
        raise KioskNotConfigured(f"Clock-in PINs aren't set up on the server: {problem}. Ask your administrator.")
    return secret.encode()


def pin_hash(comp_id: int, pin: str) -> str:
    return hmac.new(kiosk_secret(), f"{comp_id}:{pin}".encode(), hashlib.sha256).hexdigest()


def _fernet():
    import base64
    from cryptography.fernet import Fernet
    key = hashlib.sha256(b"proshifts-pin-display:" + kiosk_secret()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_pin(pin: str) -> str:
    return _fernet().encrypt(pin.encode()).decode()


def decrypt_pin(token: str):
    from cryptography.fernet import InvalidToken
    try:
        return _fernet().decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return None          # e.g. KIOSK_PIN_SECRET was changed since the PIN was set


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class KioskService:

    # ── Personal PIN (the employee sets it) ───────────────────────────────────
    def pin_status(self, user_id: int) -> dict:
        emps = Employment.query.filter_by(user_id=user_id, status="active").all()
        set_at = [e.kiosk_pin_set_at for e in emps if e.kiosk_pin_hash and e.kiosk_pin_set_at]
        can_show = any(e.kiosk_pin_hash and e.kiosk_pin_encrypted for e in emps)
        return {"is_set": bool(set_at), "set_at": max(set_at).isoformat() if set_at else None,
                "can_show": can_show}

    def reveal_pin(self, user_id: int) -> str:
        """The employee's own PIN, for their profile. Nobody else can call this for them."""
        for e in Employment.query.filter_by(user_id=user_id, status="active").all():
            if e.kiosk_pin_hash and e.kiosk_pin_encrypted:
                pin = decrypt_pin(e.kiosk_pin_encrypted)
                if pin and hmac.compare_digest(pin_hash(e.comp_id, pin), e.kiosk_pin_hash):
                    return pin
        raise LookupError("Change your PIN once to see it here.")

    def set_pin(self, user_id: int, pin: str, confirm: str) -> dict:
        pin, confirm = str(pin or ""), str(confirm or "")
        if len(pin) != 4 or not pin.isdigit():
            raise ValueError("Your PIN must be exactly 4 digits.")
        if pin != confirm:
            raise ValueError("The two PINs don't match.")
        if pin in WEAK_PINS:
            raise ValueError("That PIN is too easy to guess. Choose another.")
        emps = Employment.query.filter_by(user_id=user_id, status="active").all()
        if not emps:
            raise PermissionError("You need an active job to set a clock-in PIN.")
        for comp_id in {e.comp_id for e in emps}:
            h = pin_hash(comp_id, pin)
            taken = Employment.query.filter(
                Employment.comp_id == comp_id, Employment.kiosk_pin_hash == h,
                Employment.user_id != user_id,
            ).first()
            if taken:
                # Doesn't say whose. Setting a PIN is rate limited, so this can't be used
                # to map out everyone's PINs.
                raise ValueError("That PIN isn't available. Choose another.")
        now = datetime.utcnow()
        enc = encrypt_pin(pin)
        for e in emps:
            e.kiosk_pin_hash = pin_hash(e.comp_id, pin)
            e.kiosk_pin_encrypted = enc
            e.kiosk_pin_set_at = now
        db.session.commit()
        log.info("clock-in PIN set by user %s", user_id)  # never the PIN
        return self.pin_status(user_id)

    def clear_pin(self, *, manager_user_id: int, target_user_id: int) -> None:
        """A manager resets a forgotten PIN (they never see it); the employee sets a new one."""
        from services.rbac_service import APPROVER_ROLES, company_role_employment
        mgr = company_role_employment(manager_user_id, APPROVER_ROLES)
        if not mgr:
            raise PermissionError("Only an owner or manager can reset a clock-in PIN.")
        emps = Employment.query.filter_by(user_id=target_user_id, comp_id=mgr.comp_id).all()
        if not emps:
            raise ValueError("Employee not found")
        for e in emps:
            e.kiosk_pin_hash = None
            e.kiosk_pin_encrypted = None
            e.kiosk_pin_set_at = None
        db.session.commit()
        log.info("clock-in PIN of user %s reset by user %s", target_user_id, manager_user_id)

    # ── Devices (a manager sets them up) ──────────────────────────────────────
    def create_device(self, *, manager_user_id: int, location_id: int, name: str) -> tuple:
        from services.rbac_service import APPROVER_ROLES, require_location_role
        require_location_role(manager_user_id, location_id, APPROVER_ROLES)
        name = (name or "").strip()[:60] or "Punch-in tablet"
        token = secrets.token_urlsafe(32)
        dev = KioskDevice(location_id=location_id, name=name, token_hash=_token_hash(token), created_by=manager_user_id)
        db.session.add(dev)
        db.session.commit()
        log.info("kiosk device %s created at location %s by user %s", dev.device_id, location_id, manager_user_id)
        return dev, token  # the token is shown once, to the tablet

    # ── Setup codes: set a tablet up without signing in on it ────────────────
    CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no 0/O, 1/I/L
    CODE_MINUTES = 10

    @staticmethod
    def _norm_code(code) -> str:
        return "".join(ch for ch in str(code or "").upper() if ch.isalnum())

    def create_setup_code(self, *, manager_user_id: int, location_id: int, name: str) -> dict:
        """A one-time code (10 minutes) the manager types on the tablet. Only managers of
        that store; the code is stored hashed and never logged."""
        from services.rbac_service import APPROVER_ROLES, require_location_role
        require_location_role(manager_user_id, location_id, APPROVER_ROLES)
        raw = "".join(secrets.choice(self.CODE_ALPHABET) for _ in range(8))
        now = datetime.utcnow()
        db.session.add(KioskSetupCode(
            code_hash=_token_hash(raw), location_id=location_id,
            name=(name or "").strip()[:60] or "Punch-in tablet", created_by=manager_user_id,
            created_at=now, expires_at=now + timedelta(minutes=self.CODE_MINUTES)))
        db.session.commit()
        log.info("kiosk setup code made for location %s by user %s", location_id, manager_user_id)
        return {"code": f"{raw[:4]}-{raw[4:]}", "expires_in_minutes": self.CODE_MINUTES}

    def redeem_setup_code(self, code) -> tuple:
        """The tablet's side: a valid, unused, unexpired code becomes a device + token.
        Anything else is the same error, so codes can't be probed."""
        raw = self._norm_code(code)
        now = datetime.utcnow()
        row = (KioskSetupCode.query.filter_by(code_hash=_token_hash(raw)).with_for_update().first()
               if len(raw) == 8 else None)
        if not row or row.used_at or row.expires_at < now:
            raise ValueError("That code isn't valid. Get a new one from Settings → Punch-in tablets.")
        row.used_at = now
        token = secrets.token_urlsafe(32)
        dev = KioskDevice(location_id=row.location_id, name=row.name, token_hash=_token_hash(token),
                          created_by=row.created_by)
        db.session.add(dev)
        db.session.commit()
        log.info("kiosk device %s set up with a code at location %s", dev.device_id, row.location_id)
        return dev, token

    def list_devices(self, *, manager_user_id: int, location_id: int):
        from services.rbac_service import APPROVER_ROLES, require_location_role
        require_location_role(manager_user_id, location_id, APPROVER_ROLES)
        return KioskDevice.query.filter_by(location_id=location_id, revoked_at=None).order_by(KioskDevice.created_at).all()

    def revoke_device(self, *, manager_user_id: int, device_id: int):
        from services.rbac_service import APPROVER_ROLES, require_location_role
        dev = KioskDevice.query.get(device_id)
        if not dev:
            raise ValueError("Tablet not found")
        require_location_role(manager_user_id, dev.location_id, APPROVER_ROLES)
        dev.revoked_at = datetime.utcnow()
        db.session.commit()
        log.info("kiosk device %s revoked by user %s", device_id, manager_user_id)

    def device_for_token(self, token: str):
        if not token:
            return None
        dev = KioskDevice.query.filter_by(token_hash=_token_hash(token)).first()
        if not dev or dev.revoked_at:
            return None
        return dev

    @staticmethod
    def serialize_device(dev: KioskDevice) -> dict:
        return {
            "device_id": dev.device_id,
            "location_id": dev.location_id,
            "location_name": dev.location.loc_name if dev.location else None,
            "name": dev.name,
            "created_at": dev.created_at.isoformat(),
            "last_seen_at": dev.last_seen_at.isoformat() if dev.last_seen_at else None,
        }

    # ── Today's list (the tablet's start screen) ──────────────────────────────
    ACTIONS = {"not_started": ["clock_in"], "working": ["break_start", "clock_out"],
               "on_break": ["break_end"]}

    @staticmethod
    def _short_name(user) -> str:
        """"Riley C." — first name and last initial, all a shared screen needs."""
        name = (user.display_name or user.username or "").strip() if user else ""
        if "@" in name:
            name = name.split("@")[0].replace(".", " ").title()
        parts = name.split()
        if not parts:
            return "Team member"
        return parts[0] if len(parts) == 1 else f"{parts[0]} {parts[-1][0].upper()}."

    def _today(self, dev: KioskDevice):
        """[(user, shift, status, since)] for everyone with a published shift at this
        tablet's store today who hasn't finished it. One row per person: the shift they are
        on, or the one nearest to now."""
        loc = dev.location or Location.query.get(dev.location_id)
        tz = tzu.location_tz(loc)
        now = tzu.utc_now()
        day_start, day_end = tzu.day_bounds(tz, tzu.local_today(tz))
        shifts = (Shift.query.filter(Shift.location_id == dev.location_id, Shift.status == "published",
                                     Shift.start_time < day_end, Shift.end_time > day_start).all())
        candidates = {}
        for s in shifts:
            for a in s.assignments:
                candidates.setdefault(a.user_id, []).append(s)

        rows = []
        for user_id, their_shifts in candidates.items():
            active = TimeEntry.query.filter_by(user_id=user_id, clock_out=None).first()
            if active and active.shift_id in {s.shift_id for s in their_shifts}:
                shift = next(s for s in their_shifts if s.shift_id == active.shift_id)
                brk = next((b for b in active.breaks if b.break_end is None), None)
                status, since = ("on_break", brk.break_start) if brk else ("working", active.clock_in)
            else:
                done = {e.shift_id for e in TimeEntry.query.filter(
                    TimeEntry.user_id == user_id, TimeEntry.clock_out.isnot(None),
                    TimeEntry.shift_id.in_([s.shift_id for s in their_shifts])).all()}
                open_ = [s for s in their_shifts
                         if s.shift_id not in done and tzu.as_aware_utc(s.end_time) > now]
                if not open_:
                    continue          # finished (or missed) every shift here today: off the list
                shift = min(open_, key=lambda s: abs((tzu.as_aware_utc(s.start_time) - now).total_seconds()))
                status, since = "not_started", None
            user = next(a.user for a in shift.assignments if a.user_id == user_id)
            rows.append((user, shift, status, since))
        # Whoever's start is closest to now first: the people about to walk up to the tablet.
        rows.sort(key=lambda r: abs((tzu.as_aware_utc(r[1].start_time) - now).total_seconds()))
        return rows

    def today_list(self, dev: KioskDevice) -> dict:
        loc = dev.location or Location.query.get(dev.location_id)
        tz = tzu.location_tz(loc)
        people = []
        rows = self._today(dev)
        with_pin = {e.user_id for e in Employment.query.filter(
            Employment.user_id.in_([u.user_id for u, *_ in rows] or [0]),
            Employment.comp_id == loc.comp_id, Employment.status == "active",
            Employment.kiosk_pin_hash.isnot(None)).all()}
        # Same suggestions as the manager dashboard's "Breaks next".
        from services.break_suggestion_service import break_suggestions
        breaks = {b["user_id"]: {"status": b["status"], "due_at": b["due_at"], "minutes": b.get("minutes")}
                  for b in break_suggestions(dev.location_id)["people"]}
        for user, shift, status, since in rows:
            people.append({
                "user_id": user.user_id,
                "name": self._short_name(user),
                "role": shift.role.name if shift.role else None,
                "start": tzu.format_local_time(shift.start_time, tz),
                "end": tzu.format_local_time(shift.end_time, tz),
                "status": status,
                "since": tzu.format_local_time(since, tz) if since else None,
                "options": self.ACTIONS[status],
                # No PIN yet: the tablet asks a manager to approve with their own PIN.
                "has_pin": user.user_id in with_pin,
                "break": breaks.get(user.user_id),
            })
        return {"people": people, "now": tzu.format_local_time(tzu.utc_now(), tz)}

    # ── Punch ─────────────────────────────────────────────────────────────────
    def punch(self, dev: KioskDevice, pin: str, action: str = "auto", user_id=None,
              manager_pin=None) -> dict:
        now = datetime.utcnow()
        if dev.locked_until and dev.locked_until > now:
            raise KioskLocked("Too many wrong PINs. Try again in a few minutes.")
        dev.last_seen_at = now

        approver = None
        if manager_pin is not None and user_id is not None:
            # Manager override for someone who hasn't created a PIN yet.
            emp, approver = self._identify_override(dev, int(user_id), manager_pin)
        else:
            emp = self._identify(dev, pin, user_id)
        if not emp:
            dev.failed_attempts = (dev.failed_attempts or 0) + 1
            if dev.failed_attempts >= MAX_FAILS:
                dev.locked_until = now + timedelta(minutes=LOCK_MINUTES)
                dev.failed_attempts = 0
                log.warning("kiosk device %s locked after repeated wrong PINs", dev.device_id)
            db.session.commit()
            raise ValueError(INVALID_PIN)
        dev.failed_attempts = 0
        db.session.commit()

        user = emp.user
        first = ((user.display_name or user.username or "").split() or ["there"])[0] if user else "there"
        if "@" in first:
            first = first.split("@")[0]
        active = time_svc.get_active(emp.user_id)
        on_break = bool(active and any(b.break_end is None for b in active.breaks))

        if user_id is not None:
            # Chosen from the list: only the action that fits where they are in their shift.
            row = next((r for r in self._today(dev) if r[0].user_id == emp.user_id), None)
            allowed = self.ACTIONS[row[2]] if row else []
            if action not in allowed:
                raise ValueError({
                    "clock_in": "You're already clocked in.",
                    "clock_out": "You're not clocked in." if not active else "End your break first.",
                    "break_start": "You're not clocked in." if not active else "You're already on a break.",
                    "break_end": "You're not on a break.",
                }.get(action, "Choose what you're doing."))

        if action == "auto":
            if not active:
                action = "clock_in"
            elif on_break:
                action = "break_end"
            else:
                # Clocked in: let them choose (break or clock out) without re-checking anything.
                return {"status": "choose", "first_name": first, "options": ["break_start", "clock_out"]}

        tz = tzu.location_tz(dev.location)
        if action == "clock_in":
            shift = self._shift_to_clock_into(emp.user_id, dev.location_id, tz)
            entry = time_svc.clock_in(user_id=emp.user_id, shift_id=shift.shift_id, via_kiosk=True)
            entry.notes = f"Punch-in tablet: {dev.name}" + (
                f" · approved by {self._short_name(approver.user)} (no PIN yet)" if approver else "")
            db.session.commit()
            done = "clocked_in"
        elif action == "clock_out":
            if not active:
                raise ValueError("You're not clocked in.")
            time_svc.clock_out(user_id=emp.user_id)
            shift = Shift.query.get(active.shift_id) if active.shift_id else None
            done = "clocked_out"
        elif action == "break_start":
            if not active:
                raise ValueError("You're not clocked in.")
            time_svc.start_break(user_id=emp.user_id)
            shift = Shift.query.get(active.shift_id) if active.shift_id else None
            done = "break_started"
        elif action == "break_end":
            time_svc.end_break(user_id=emp.user_id)
            shift = Shift.query.get(active.shift_id) if active and active.shift_id else None
            done = "break_ended"
        else:
            raise ValueError("Unknown action")
        if approver:
            log.info("kiosk device %s: %s for user %s approved by user %s (no PIN yet)",
                     dev.device_id, done, emp.user_id, approver.user_id)
        else:
            log.info("kiosk device %s: %s for user %s", dev.device_id, done, emp.user_id)
        extra = {"time": tzu.format_local_time(tzu.utc_now(), tz)}
        if approver:
            extra["approved_by"] = self._short_name(approver.user)
        if done == "break_started":
            extra["break_minutes"] = time_svc.get_clock_settings(emp.user_id).get("break_duration_mins")
        elif done == "break_ended":
            last = (BreakEntry.query.filter_by(entry_id=active.entry_id)
                    .order_by(BreakEntry.break_start.desc()).first()) if active else None
            extra["break_length"] = last.duration_minutes if last else None
        elif done == "clocked_out":
            ended = TimeEntry.query.get(active.entry_id)
            extra["worked_minutes"] = ended.total_minutes if ended else None
        return {
            **extra,
            "status": done,
            "first_name": first,
            # Only what the person needs; nothing else about them is shown on a shared screen.
            "shift": {
                "start": tzu.format_local_time(shift.start_time, tz),
                "end": tzu.format_local_time(shift.end_time, tz),
                "role": shift.role.name if shift.role else None,
            } if shift else None,
        }

    def _identify(self, dev: KioskDevice, pin: str, user_id=None):
        pin = str(pin or "")
        if len(pin) != 4 or not pin.isdigit():
            return None
        loc = dev.location or Location.query.get(dev.location_id)
        if not loc:
            return None
        # The PIN is the person's own within the company (it's the same on every job of
        # theirs there). With a name picked from the list, it must be that person's PIN.
        emps = Employment.query.filter_by(comp_id=loc.comp_id, status="active",
                                          kiosk_pin_hash=pin_hash(loc.comp_id, pin)).all()
        if user_id is not None:
            emps = [e for e in emps if e.user_id == int(user_id)]
        if not emps:
            return None
        # Works here, or has a shift here today (borrowed from another store). Prefer the
        # job at this store.
        here = next((e for e in emps if e.location_id == dev.location_id), None)
        if here:
            return here
        scheduled = (ShiftAssignment.query.join(Shift, Shift.shift_id == ShiftAssignment.shift_id)
                     .filter(ShiftAssignment.user_id == emps[0].user_id,
                             Shift.location_id == dev.location_id, Shift.status == "published")
                     .first())
        return emps[0] if scheduled else None

    def _identify_override(self, dev: KioskDevice, user_id: int, manager_pin: str):
        """(employee's job, approving manager's job) when a supervisor or above at this
        store approves a punch for someone who hasn't created a PIN. (None, None) otherwise:
        the person has a PIN (they must use it), the PIN isn't a leader's here, or the leader
        is approving their own punch."""
        from utils.roles import SUPERVISOR, emp_level
        loc = dev.location or Location.query.get(dev.location_id)
        pin = str(manager_pin or "")
        if not loc or len(pin) != 4 or not pin.isdigit():
            return None, None
        person = Employment.query.filter_by(user_id=user_id, comp_id=loc.comp_id, status="active").all()
        if not person or any(e.kiosk_pin_hash for e in person):
            return None, None
        mgr = Employment.query.filter_by(comp_id=loc.comp_id, location_id=dev.location_id, status="active",
                                         kiosk_pin_hash=pin_hash(loc.comp_id, pin)).first()
        if not mgr or mgr.user_id == user_id or emp_level(mgr) < SUPERVISOR:
            return None, None
        here = next((e for e in person if e.location_id == dev.location_id), None)
        if not here and not any(r[0].user_id == user_id for r in self._today(dev)):
            return None, None
        return here or person[0], mgr

    @staticmethod
    def _shift_to_clock_into(user_id, location_id, tz) -> Shift:
        """Their published shift here whose clock-in window is now (or the nearest one
        today, so the clock-in rules can say 'too early' / 'window passed')."""
        now = tzu.utc_now()
        day_start, day_end = tzu.day_bounds(tz, tzu.local_today(tz))
        shifts = (
            Shift.query.join(ShiftAssignment, ShiftAssignment.shift_id == Shift.shift_id)
            .filter(ShiftAssignment.user_id == user_id, Shift.location_id == location_id,
                    Shift.status == "published",
                    Shift.start_time < day_end + timedelta(hours=1),
                    Shift.end_time > day_start)
            .all()
        )
        if not shifts:
            raise ValueError("You're not scheduled to work here today. Ask your manager.")
        return min(shifts, key=lambda s: abs((tzu.as_aware_utc(s.start_time) - now).total_seconds()))
