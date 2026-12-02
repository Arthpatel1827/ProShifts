# services/time_entry_service.py
import secrets
import hashlib
from datetime import datetime, timezone, timedelta
from typing import Optional, List, Dict, Any

from extensions import db
from utils import timezones as tzu
from models import TimeEntry, BreakEntry, Shift, ShiftAssignment, Company, Employment, Location, TimeEntryAudit
from utils.roles import APPROVER_ROLES, MANAGER_ROLES, OWNER_ROLES

from services.attendance_service import AttendanceService, policy as attendance_policy  # noqa: E402

class TimeEntryService:

    # ── Clock in ──────────────────────────────────────────────────────────────
    def clock_in(self, *, user_id, shift_id=None, notes=None,
                latitude=None, longitude=None, pin=None, via_kiosk=False) -> TimeEntry:

        if self._get_active(user_id):
            raise ValueError("You are already clocked in. Clock out first.")

        company = self._get_company(user_id)
        method  = company.clock_in_method if company else "gps"

        if via_kiosk:
            # The store's own tablet, set up by a manager, is the proof of being at work:
            # no phone GPS or daily PIN. Manager-only mode still applies.
            if method == "manager_only":
                raise ValueError("Clock-in is managed by your manager.")
        elif method == "kiosk_pin":
            raise ValueError("Clock in on the store's punch-in tablet with your personal PIN.")
        elif method == "gps":
            if latitude is None or longitude is None:
                raise ValueError("Location required to clock in.")
            if company:
                location = self._get_location(user_id, shift_id)
                if location and location.loc_lat is not None and location.loc_lng is not None:
                    if not self._within_radius(
                        latitude, longitude,
                        location.loc_lat, location.loc_lng,
                        company.gps_radius_meters,
                    ):
                        raise ValueError(
                            f"You must be within {company.gps_radius_meters}m of your "
                            f"location to clock in."
                        )
                # If location has no GPS coords configured, GPS check passes gracefully

        elif method == "qr_pin":
            if not pin:
                raise ValueError("PIN is required to clock in.")
            if not company or not self._verify_pin(pin, company):
                raise ValueError("Invalid or expired PIN.")

        elif method == "manager_only":
            raise ValueError("Clock-in is managed by your manager.")

        # Shift time window: the store's attendance policy (default ±15 minutes)
        if shift_id:
            assignment = ShiftAssignment.query.filter_by(
                shift_id=shift_id, user_id=user_id
            ).first()
            if not assignment:
                raise ValueError("You are not assigned to this shift.")

            from models import Shift
            shift = Shift.query.get(shift_id)
            if shift:
                now         = datetime.now(timezone.utc)
                shift_start = shift.start_time
                if shift_start.tzinfo is None:
                    shift_start = shift_start.replace(tzinfo=timezone.utc)

                pol = attendance_policy(shift.location_id)
                window_open  = shift_start - timedelta(minutes=pol["early_clock_in_minutes"])
                window_close = shift_start + timedelta(minutes=pol["late_clock_in_minutes"])

                if now < window_open:
                    mins_until = int((window_open - now).total_seconds() / 60)
                    # Shown in the location's local time, not the database's timezone.
                    tz = tzu.location_tz(shift.location)
                    raise ValueError(
                        f"Too early to clock in. You can clock in from "
                        f"{tzu.format_local_time(window_open, tz)} "
                        f"(in {mins_until} minutes)."
                    )
                if now > window_close:
                    raise ValueError(
                        f"Clock-in window has passed ({pol['late_clock_in_minutes']} min after shift start). "
                        "Please ask your manager to clock you in manually."
                    )

        entry = TimeEntry(
            user_id=user_id,
            shift_id=shift_id,
            clock_in=datetime.now(timezone.utc),
            notes=notes,
            clock_in_source="kiosk" if via_kiosk else "employee",
        )
        db.session.add(entry)
        db.session.commit()
        AttendanceService().after_clock_in(entry)
        return entry

    # ── Manager clocks in employee ────────────────────────────────────────────
    def manager_clock_in(
        self,
        *,
        manager_user_id: int,
        target_user_id:  int,
        shift_id:        Optional[int] = None,
        notes:           Optional[str] = None,
    ) -> TimeEntry:
        self._assert_manager(manager_user_id, target_user_id)

        if self._get_active(target_user_id):
            raise ValueError("Employee is already clocked in.")

        if shift_id:
            assignment = ShiftAssignment.query.filter_by(
                shift_id=shift_id, user_id=target_user_id
            ).first()
            if not assignment:
                raise ValueError("Employee is not assigned to this shift.")

        entry = TimeEntry(
            user_id=target_user_id,
            shift_id=shift_id,
            clock_in=datetime.now(timezone.utc),
            notes=notes,
            clock_in_source="manager",
        )
        db.session.add(entry)
        db.session.commit()
        AttendanceService().after_clock_in(entry)
        return entry

    # ── Manager clocks out employee ───────────────────────────────────────────
    def manager_clock_out(
        self,
        *,
        manager_user_id: int,
        target_user_id:  int,
    ) -> TimeEntry:
        self._assert_manager(manager_user_id, target_user_id)
        active = self._get_active(target_user_id)
        if not active:
            raise ValueError("Employee is not currently clocked in.")
        return self._do_clock_out(active, source="manager")

    # ── Start break ───────────────────────────────────────────────────────────
    def start_break(self, *, user_id: int, kind: Optional[str] = None) -> BreakEntry:
        # Locked until commit: two taps arriving together (a double-tap on the tablet or the
        # phone) wait for each other, so the second sees the first break and is refused.
        active = self._get_active(user_id, lock=True)
        if not active:
            raise ValueError("You must be clocked in to take a break.")

        ongoing_break = next(
            (b for b in active.breaks if b.break_end is None), None
        )
        if ongoing_break:
            raise ValueError("You are already on a break.")

        company = self._get_company(user_id)

        if company and company.max_breaks_per_shift is not None:
            completed = [b for b in active.breaks if b.break_end is not None]
            if len(completed) >= company.max_breaks_per_shift:
                raise ValueError(
                    f"Maximum {company.max_breaks_per_shift} break(s) allowed per shift."
                )

        if kind not in (None, "eating", "rest"):
            raise ValueError("Break type must be eating or rest.")
        brk = BreakEntry(
            entry_id=active.entry_id,
            break_start=datetime.now(timezone.utc),
            kind=kind,
            # An eating period follows the company's paid-break setting; a rest break at work is paid.
            paid=None if kind is None else (bool(company.paid_break) if kind == "eating" and company else kind == "rest"),
        )
        db.session.add(brk)
        db.session.commit()
        return brk

    # ── End break ─────────────────────────────────────────────────────────────
    def end_break(self, *, user_id: int) -> BreakEntry:
        active = self._get_active(user_id, lock=True)
        if not active:
            raise ValueError("You are not clocked in.")

        ongoing = next(
            (b for b in active.breaks if b.break_end is None), None
        )
        if not ongoing:
            raise ValueError("You are not currently on a break.")

        now = datetime.now(timezone.utc)
        break_start = ongoing.break_start
        if break_start.tzinfo is None:
            break_start = break_start.replace(tzinfo=timezone.utc)

        duration_mins = int((now - break_start).total_seconds() / 60)
        ongoing.break_end        = now
        ongoing.duration_minutes = duration_mins
        db.session.commit()
        return ongoing

    # ── Clock out ─────────────────────────────────────────────────────────────
    def clock_out(self, *, user_id: int, notes: Optional[str] = None) -> TimeEntry:
        active = self._get_active(user_id)
        if not active:
            raise ValueError("You are not currently clocked in.")

        ongoing = next((b for b in active.breaks if b.break_end is None), None)
        if ongoing:
            now = datetime.now(timezone.utc)
            break_start = ongoing.break_start
            if break_start.tzinfo is None:
                break_start = break_start.replace(tzinfo=timezone.utc)
            ongoing.break_end        = now
            ongoing.duration_minutes = int((now - break_start).total_seconds() / 60)

        if active.shift_id:
            from models import Shift
            shift = Shift.query.get(active.shift_id)
            if shift:
                now       = datetime.now(timezone.utc)
                shift_end = shift.end_time
                if shift_end.tzinfo is None:
                    shift_end = shift_end.replace(tzinfo=timezone.utc)

                pol = attendance_policy(shift.location_id)
                window_open  = shift_end - timedelta(minutes=pol["early_clock_out_minutes"])
                window_close = shift_end + timedelta(minutes=pol["late_clock_out_minutes"])

                if now < window_open:
                    mins_left = int((window_open - now).total_seconds() / 60)
                    tz = tzu.location_tz(shift.location)
                    raise ValueError(
                        f"Too early to clock out. Your shift ends at "
                        f"{tzu.format_local_time(shift_end, tz)} "
                        f"({mins_left} minutes remaining)."
                    )
                if now > window_close:
                    raise ValueError(
                        f"Clock-out window has passed ({pol['late_clock_out_minutes']} min after shift end). "
                        "Please ask your manager to clock you out manually."
                    )

        if notes:
            active.notes = notes

        return self._do_clock_out(active, source="employee")

    # ── Get active entry ──────────────────────────────────────────────────────
    def get_active(self, user_id: int) -> Optional[TimeEntry]:
        return self._get_active(user_id)

    # ── Get history ───────────────────────────────────────────────────────────
    def get_history(self, user_id: int, limit: int = 30) -> List[TimeEntry]:
        return (
            TimeEntry.query
            .filter_by(user_id=user_id)
            .filter(TimeEntry.clock_out.isnot(None))
            .order_by(TimeEntry.clock_in.desc())
            .limit(limit)
            .all()
        )

    # ── Weekly summary ────────────────────────────────────────────────────────
    def get_weekly_summary(self, user_id: int) -> Dict[str, Any]:
        # This week = since Monday 00:00 at the employee's location.
        tz          = tzu.user_tz(user_id)
        monday      = tzu.week_monday(tzu.local_today(tz))
        week_start, _ = tzu.day_bounds(tz, monday)
        entries = TimeEntry.query.filter(
            TimeEntry.user_id  == user_id,
            TimeEntry.clock_in >= week_start,
            TimeEntry.clock_out.isnot(None),
        ).all()

        total_minutes  = sum(e.total_minutes or 0 for e in entries)
        total_breaks   = sum(
            sum(b.duration_minutes or 0 for b in e.breaks)
            for e in entries
        )
        return {
            "week_start":    monday.isoformat(),
            "total_entries": len(entries),
            "total_minutes": total_minutes,
            "total_hours":   round(total_minutes / 60, 2),
            "break_minutes": total_breaks,
        }

    # ── Get today's shift ─────────────────────────────────────────────────────
    def get_today_shift(self, user_id: int) -> Optional[Dict]:
        from models import Shift
        # Local calendar day at the employee's location, plus an overnight shift from
        # yesterday that is still running.
        tz    = tzu.user_tz(user_id)
        now   = tzu.utc_now()
        start, end = tzu.day_bounds(tz, tzu.local_today(tz))

        candidates = (
            Shift.query
            .join(ShiftAssignment, ShiftAssignment.shift_id == Shift.shift_id)
            .filter(
                ShiftAssignment.user_id == user_id,
                Shift.status            == "published",
                Shift.start_time        <  end,
                db.or_(Shift.start_time >= start, Shift.end_time > now),
            )
            .order_by(Shift.start_time.asc())
            .all()
        )
        # In-progress first, otherwise the earliest shift today (previous behaviour).
        shift = next(
            (s for s in candidates if tzu.as_aware_utc(s.start_time) <= now < tzu.as_aware_utc(s.end_time)),
            None,
        ) or next((s for s in candidates if tzu.as_aware_utc(s.start_time) >= start), None)
        if not shift:
            return None
        return {
            "shift_id":   shift.shift_id,
            "role":       shift.role.name if shift.role else "Shift",
            "start_time": shift.start_time.isoformat(),
            "end_time":   shift.end_time.isoformat(),
            "location":   shift.location.loc_name if shift.location else "",
            "timezone":   shift.location.timezone if shift.location else None,
        }

    # ── Get clock settings for user's company ─────────────────────────────────
    def get_clock_settings(self, user_id: int) -> Dict:
        company = self._get_company(user_id)
        if not company:
            return {
                "clock_in_method":      "gps",
                "break_duration_mins":  30,
                "max_breaks_per_shift": None,
                "paid_break":           False,
                "gps_radius_meters":    100,
            }
        # Only when the current PIN stops working — the PIN itself is stored hashed and is
        # shown once, to the manager who generates it.
        pin_expires_at = None
        if company.clock_in_pin and company.pin_generated_at:
            generated = company.pin_generated_at
            if generated.tzinfo is None:
                generated = generated.replace(tzinfo=timezone.utc)
            expires = generated + timedelta(hours=24)
            if expires > datetime.now(timezone.utc):
                pin_expires_at = expires.isoformat()
        return {
            "clock_in_method":      company.clock_in_method,
            "break_duration_mins":  company.break_duration_mins,
            "max_breaks_per_shift": company.max_breaks_per_shift,
            "paid_break":           company.paid_break,
            "gps_radius_meters":    company.gps_radius_meters,
            "pin_expires_at":       pin_expires_at,
        }

    # ── Update clock settings (owner/manager only) ────────────────────────────
    def update_clock_settings(
        self,
        *,
        manager_user_id:     int,
        clock_in_method:     Optional[str]  = None,
        break_duration_mins: Optional[int]  = None,
        max_breaks:          Optional[int]  = None,
        paid_break:          Optional[bool] = None,
        gps_radius_meters:   Optional[int]  = None,
    ) -> Company:
        company = self._approver_company(manager_user_id)

        if clock_in_method and clock_in_method in ("manager_only", "gps", "qr_pin", "kiosk_pin"):
            company.clock_in_method = clock_in_method

        if break_duration_mins is not None and break_duration_mins >= 0:
            company.break_duration_mins = break_duration_mins

        if max_breaks is not None:
            company.max_breaks_per_shift = max_breaks if max_breaks > 0 else None

        if paid_break is not None:
            company.paid_break = paid_break

        if gps_radius_meters and gps_radius_meters in (50, 100, 200, 500):
            company.gps_radius_meters = gps_radius_meters

        db.session.commit()
        return company

    # ── Generate daily PIN ────────────────────────────────────────────────────
    def generate_pin(self, manager_user_id: int) -> str:
        # Staff must never see the PIN: it's what proves they're at the store.
        company = self._approver_company(manager_user_id)
        pin = f"{secrets.randbelow(9000) + 1000}"
        company.clock_in_pin     = self._hash_pin(pin)
        company.pin_generated_at = datetime.now(timezone.utc)
        db.session.commit()
        return pin

    # ── Manager corrections to worked time ────────────────────────────────────
    # Scheduled shifts are edited in ShiftService; this is the record of what was
    # actually worked. Every change keeps the old value in time_entry_audit.
    MAX_ENTRY_HOURS = 24

    def list_for_location(self, *, manager_user_id, location_id, week_start):
        """Time entries of everyone at this location for the local week."""
        from services.rbac_service import require_location_role
        require_location_role(manager_user_id, location_id)
        day = tzu.parse_date(week_start)
        if not day:
            raise ValueError("week_start must be YYYY-MM-DD")
        tz = tzu.location_tz_by_id(location_id)
        ws, we = tzu.week_bounds(tz, day)
        user_ids = [e.user_id for e in Employment.query.filter_by(location_id=location_id).all()]
        entries = TimeEntry.query.filter(
            TimeEntry.user_id.in_(user_ids or [0]),
            TimeEntry.clock_in >= ws, TimeEntry.clock_in < we,
        ).order_by(TimeEntry.clock_in.asc()).all()
        # Someone working at two locations: only entries for this location's shifts,
        # or entries with no shift if this is their location.
        out = []
        for e in entries:
            if e.shift_id and e.shift and e.shift.location_id != location_id:
                continue
            out.append(e)
        return out

    def correct_entry(self, *, manager_user_id, entry_id, reason, clock_in=None, clock_out=None):
        entry, tz = self._correctable(manager_user_id, entry_id)
        reason = self._reason(reason)
        new_in = self._parse_local(clock_in, tz) if clock_in else tzu.as_aware_utc(entry.clock_in)
        new_out = self._parse_local(clock_out, tz) if clock_out else tzu.as_aware_utc(entry.clock_out)
        if new_out is not None:
            if new_out <= new_in:
                raise ValueError("Clock-out must be after clock-in")
            if new_out - new_in > timedelta(hours=self.MAX_ENTRY_HOURS):
                raise ValueError(f"A time entry can't be longer than {self.MAX_ENTRY_HOURS} hours")
        if new_out and new_out > tzu.utc_now() + timedelta(minutes=1):
            raise ValueError("Clock-out can't be in the future")
        if new_in > tzu.utc_now() + timedelta(minutes=1):
            raise ValueError("Clock-in can't be in the future")
        for b in entry.breaks:
            bs, be = tzu.as_aware_utc(b.break_start), tzu.as_aware_utc(b.break_end)
            if bs < new_in or (new_out and (be or bs) > new_out):
                raise ValueError("A break would fall outside the corrected times; fix the break first")
        self._assert_no_entry_overlap(entry, new_in, new_out)
        from services.attendance_service import entry_location
        from services.pay_period_service import PayPeriodService
        if PayPeriodService.closed_at(entry_location(entry), new_in):
            raise ValueError("The new time falls in a closed pay period. An owner must reopen that period first.")

        changed = False
        if clock_in and new_in != tzu.as_aware_utc(entry.clock_in):
            self._audit(entry, manager_user_id, "clock_in", entry.clock_in, new_in, reason)
            entry.clock_in, changed = new_in, True
        if clock_out and new_out != tzu.as_aware_utc(entry.clock_out):
            self._audit(entry, manager_user_id, "clock_out", entry.clock_out, new_out, reason)
            entry.clock_out, changed = new_out, True
        if not changed:
            raise ValueError("Nothing to change")
        self._finish_correction(entry, manager_user_id)
        return entry

    def add_break(self, *, manager_user_id, entry_id, reason, break_start, break_end):
        entry, tz = self._correctable(manager_user_id, entry_id)
        reason = self._reason(reason)
        bs, be = self._parse_local(break_start, tz), self._parse_local(break_end, tz)
        self._check_break(entry, bs, be)
        brk = BreakEntry(break_start=bs, break_end=be, duration_minutes=int((be - bs).total_seconds() // 60))
        entry.breaks.append(brk)
        db.session.flush()
        self._audit(entry, manager_user_id, "break_added", None, f"{bs.isoformat()}/{be.isoformat()}", reason, brk.break_id)
        self._finish_correction(entry, manager_user_id)
        return entry

    def update_break(self, *, manager_user_id, break_id, reason, break_start=None, break_end=None):
        brk = BreakEntry.query.get(break_id)
        if not brk:
            raise ValueError("Break not found")
        entry, tz = self._correctable(manager_user_id, brk.entry_id)
        reason = self._reason(reason)
        old = f"{tzu.as_aware_utc(brk.break_start).isoformat()}/{tzu.as_aware_utc(brk.break_end).isoformat() if brk.break_end else ''}"
        bs = self._parse_local(break_start, tz) if break_start else tzu.as_aware_utc(brk.break_start)
        be = self._parse_local(break_end, tz) if break_end else tzu.as_aware_utc(brk.break_end)
        if be is None:
            raise ValueError("Give the break an end time")
        self._check_break(entry, bs, be, ignore_break_id=brk.break_id)
        brk.break_start, brk.break_end = bs, be
        brk.duration_minutes = int((be - bs).total_seconds() // 60)
        self._audit(entry, manager_user_id, "break_changed", old, f"{bs.isoformat()}/{be.isoformat()}", reason, brk.break_id)
        self._finish_correction(entry, manager_user_id)
        return entry

    def delete_break(self, *, manager_user_id, break_id, reason):
        brk = BreakEntry.query.get(break_id)
        if not brk:
            raise ValueError("Break not found")
        entry, _ = self._correctable(manager_user_id, brk.entry_id)
        reason = self._reason(reason)
        old = f"{tzu.as_aware_utc(brk.break_start).isoformat()}/{tzu.as_aware_utc(brk.break_end).isoformat() if brk.break_end else ''}"
        self._audit(entry, manager_user_id, "break_removed", old, None, reason, brk.break_id)
        db.session.delete(brk)
        db.session.flush()
        db.session.refresh(entry)
        self._finish_correction(entry, manager_user_id)
        return entry

    def audit_log(self, *, manager_user_id, entry_id):
        self._correctable(manager_user_id, entry_id, for_read=True)
        return TimeEntryAudit.query.filter_by(entry_id=entry_id).order_by(TimeEntryAudit.changed_at.asc(),
                                                                          TimeEntryAudit.audit_id.asc()).all()

    @staticmethod
    def serialize_audit(a: TimeEntryAudit) -> dict:
        who = a.changer
        return {
            "audit_id": a.audit_id,
            "entry_id": a.entry_id,
            "break_id": a.break_id,
            "action": a.action,
            "old_value": a.old_value,
            "new_value": a.new_value,
            "reason": a.reason,
            "changed_by": a.changed_by,
            "changed_by_name": (who.display_name or who.username) if who else None,
            "changed_at": a.changed_at.isoformat(),
        }

    # helpers for corrections
    def _correctable(self, manager_user_id, entry_id, for_read=False):
        """Owner/manager at a location where the employee works (same company). Nobody
        corrects their own record except an owner (no one above them)."""
        from services.rbac_service import APPROVER_ROLES, MANAGER_ROLES
        entry = TimeEntry.query.get(entry_id)
        if not entry:
            raise ValueError("Time entry not found")
        roles = MANAGER_ROLES if for_read else APPROVER_ROLES
        loc_id = entry.shift.location_id if entry.shift_id and entry.shift else None
        target_locs = {e.location_id for e in Employment.query.filter_by(user_id=entry.user_id).all()}
        candidate_locs = {loc_id} if loc_id else target_locs
        mgr = None
        for e in Employment.query.filter_by(user_id=manager_user_id, status="active").all():
            if e.location_id in candidate_locs and e.role and e.role.name.lower() in roles:
                mgr = e
                break
        if not mgr:
            raise PermissionError("Only an owner or manager at this employee's location can correct their time")
        if not for_read and entry.user_id == manager_user_id and mgr.role.name.lower() not in OWNER_ROLES:
            raise PermissionError("You can't correct your own time entries; ask an owner")
        if not for_read:
            from services.pay_period_service import PayPeriodService
            if PayPeriodService.is_locked(entry):
                raise ValueError("This time is in a closed pay period. An owner must reopen the period first.")
        return entry, tzu.location_tz_by_id(mgr.location_id)

    @staticmethod
    def _reason(reason):
        reason = (reason or "").strip()
        if len(reason) < 3:
            raise ValueError("Give a reason for the correction (it's kept in the history)")
        return reason[:500]

    @staticmethod
    def _parse_local(value, tz):
        try:
            dt = datetime.fromisoformat(str(value))
        except ValueError:
            raise ValueError(f"Invalid time: {value}")
        return tzu.as_aware_utc(tzu.localize(dt, tz))

    def _check_break(self, entry, bs, be, ignore_break_id=None):
        if be <= bs:
            raise ValueError("A break must end after it starts")
        start = tzu.as_aware_utc(entry.clock_in)
        end = tzu.as_aware_utc(entry.clock_out) if entry.clock_out else tzu.utc_now()
        if bs < start or be > end:
            raise ValueError("The break must be inside the time worked")
        for b in entry.breaks:
            if b.break_id == ignore_break_id:
                continue
            os_, oe = tzu.as_aware_utc(b.break_start), tzu.as_aware_utc(b.break_end) if b.break_end else end
            if os_ < be and oe > bs:
                raise ValueError("Breaks can't overlap each other")

    @staticmethod
    def _assert_no_entry_overlap(entry, new_in, new_out):
        far = new_out or tzu.utc_now()
        for other in TimeEntry.query.filter(TimeEntry.user_id == entry.user_id, TimeEntry.entry_id != entry.entry_id).all():
            o_in = tzu.as_aware_utc(other.clock_in)
            o_out = tzu.as_aware_utc(other.clock_out) if other.clock_out else tzu.utc_now()
            if o_in < far and o_out > new_in:
                raise ValueError("That would overlap another time entry for this employee")

    @staticmethod
    def _audit(entry, user_id, action, old, new, reason, break_id=None):
        fmt = lambda v: v.isoformat() if hasattr(v, "isoformat") else v
        db.session.add(TimeEntryAudit(entry_id=entry.entry_id, break_id=break_id, changed_by=user_id,
                                      action=action, old_value=fmt(old), new_value=fmt(new), reason=reason))

    def _finish_correction(self, entry, manager_user_id):
        """Recompute totals the same way clock-out does, stamp who corrected it, save."""
        from services.attendance_service import entry_location
        from services.pay_period_service import PayPeriodService
        if entry.clock_out:
            worked = int((tzu.as_aware_utc(entry.clock_out) - tzu.as_aware_utc(entry.clock_in)).total_seconds() // 60)
            loc = Location.query.get(entry_location(entry)) if entry_location(entry) else None
            company = Company.query.get(loc.comp_id) if loc else None
            paid = company.paid_break if company else False
            if not paid:
                worked = max(worked - sum(b.duration_minutes or 0 for b in entry.breaks), 0)
            entry.total_minutes = worked
        entry.corrected_at = datetime.utcnow()
        entry.corrected_by = manager_user_id
        PayPeriodService.withdraw_approval(entry, manager_user_id, "time corrected after approval")
        db.session.commit()
        import logging
        logging.getLogger("proshifts.audit").info("time entry %s corrected by user %s", entry.entry_id, manager_user_id)

    # ── Serialization ─────────────────────────────────────────────────────────
    @staticmethod
    def serialize(entry: TimeEntry) -> dict:
        clock_in = entry.clock_in
        if clock_in and clock_in.tzinfo is None:
            clock_in = clock_in.replace(tzinfo=timezone.utc)

        clock_out = entry.clock_out
        if clock_out and clock_out.tzinfo is None:
            clock_out = clock_out.replace(tzinfo=timezone.utc)

        live_minutes = None
        if clock_in and not clock_out:
            live_minutes = int((datetime.now(timezone.utc) - clock_in).total_seconds() / 60)

        ongoing_break = next(
            (b for b in entry.breaks if b.break_end is None), None
        )

        breaks = [
            {
                "break_id":         b.break_id,
                "break_start":      b.break_start.isoformat() if b.break_start else None,
                "break_end":        b.break_end.isoformat()   if b.break_end   else None,
                "duration_minutes": b.duration_minutes,
                "is_active":        b.break_end is None,
            }
            for b in entry.breaks
        ]

        return {
            "entry_id":       entry.entry_id,
            "user_id":        entry.user_id,
            "shift_id":       entry.shift_id,
            "clock_in":       clock_in.isoformat()  if clock_in  else None,
            "clock_out":      clock_out.isoformat() if clock_out else None,
            "total_minutes":  entry.total_minutes,
            "live_minutes":   live_minutes,
            "notes":          entry.notes,
            "is_active":      entry.clock_out is None,
            "is_on_break":    ongoing_break is not None,
            "breaks":         breaks,
            "break_count":    len(breaks),
            "corrected_at":   entry.corrected_at.isoformat() if entry.corrected_at else None,
            "corrected_by":   entry.corrected_by,
        }

    # ── Private helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _get_active(user_id: int, lock: bool = False) -> Optional[TimeEntry]:
        q = TimeEntry.query.filter_by(user_id=user_id, clock_out=None)
        if not lock:
            return q.first()
        # Locked until commit, and re-read: anything this request loaded before taking the
        # lock (its breaks included) may already be out of date.
        entry = q.with_for_update().populate_existing().first()
        if entry is not None:
            db.session.expire(entry, ["breaks"])
        return entry

    @staticmethod
    def _approver_company(user_id: int) -> Company:
        """The company an owner/manager administers. Clock-in rules and the daily PIN are
        company-wide controls, so staff and supervisors can't change or see them."""
        from services.rbac_service import APPROVER_ROLES, company_role_employment
        emp = company_role_employment(user_id, APPROVER_ROLES)
        if not emp or not emp.company:
            raise PermissionError("Only an owner or manager can change clock-in settings.")
        return emp.company

    @staticmethod
    def _get_company(user_id: int) -> Optional[Company]:
        emp = Employment.query.filter_by(
            user_id=user_id, status="active"
        ).first()
        return emp.company if emp else None

    @staticmethod
    def _assert_manager(manager_user_id: int, target_user_id: int) -> None:
        mgr_emp = Employment.query.filter_by(
            user_id=manager_user_id, status="active"
        ).first()
        if not mgr_emp or (mgr_emp.role.name if mgr_emp.role else "").lower() \
                not in MANAGER_ROLES:
            raise PermissionError("Manager access required.")

        tgt_emp = Employment.query.filter_by(
            user_id=target_user_id,
            comp_id=mgr_emp.comp_id,
            status="active",
        ).first()
        if not tgt_emp:
            raise ValueError("Employee not found in your company.")

    @staticmethod
    def _get_location(user_id: int, shift_id: Optional[int] = None):
        """Return the Location for a shift, or fall back to the user's employment location."""
        from models import Location
        if shift_id:
            shift = Shift.query.get(shift_id)
            if shift and shift.location_id:
                return Location.query.get(shift.location_id)
        emp = Employment.query.filter_by(user_id=user_id, status="active").first()
        if emp and emp.location_id:
            return Location.query.get(emp.location_id)
        return None

    @staticmethod
    def _within_radius(
        user_lat: float,
        user_lng: float,
        loc_lat: float,
        loc_lng: float,
        radius_m: int,
    ) -> bool:
        """
        Haversine distance check.
        Returns True if the user is within radius_m metres of loc_lat/loc_lng.
        """
        import math
        R = 6_371_000  # Earth radius in metres
        phi1 = math.radians(user_lat)
        phi2 = math.radians(loc_lat)
        dphi = math.radians(loc_lat - user_lat)
        dlam = math.radians(loc_lng - user_lng)
        a = (math.sin(dphi / 2) ** 2
             + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2)
        distance = 2 * R * math.asin(math.sqrt(a))
        return distance <= radius_m

    @staticmethod
    def _hash_pin(pin: str) -> str:
        return hashlib.sha256(pin.encode()).hexdigest()

    @staticmethod
    def _verify_pin(pin: str, company: Company) -> bool:
        if not company.clock_in_pin or not company.pin_generated_at:
            return False
        generated = company.pin_generated_at
        if generated.tzinfo is None:
            generated = generated.replace(tzinfo=timezone.utc)
        if (datetime.now(timezone.utc) - generated).total_seconds() > 86400:
            return False
        hashed = hashlib.sha256(pin.encode()).hexdigest()
        return hashed == company.clock_in_pin

    @staticmethod
    def _do_clock_out(active: TimeEntry, source: str = "employee") -> TimeEntry:
        now      = datetime.now(timezone.utc)
        clock_in = active.clock_in
        if clock_in.tzinfo is None:
            clock_in = clock_in.replace(tzinfo=timezone.utc)

        total_mins = int((now - clock_in).total_seconds() / 60)

        emp     = Employment.query.filter_by(user_id=active.user_id, status="active").first()
        company = emp.company if emp else None
        paid    = company.paid_break if company else False

        if not paid:
            break_mins = sum(b.duration_minutes or 0 for b in active.breaks)
            total_mins = max(total_mins - break_mins, 0)

        active.clock_out     = now
        active.total_minutes = total_mins
        active.clock_out_source = active.clock_out_source or source
        db.session.commit()
        AttendanceService().after_clock_out(active)
        return active