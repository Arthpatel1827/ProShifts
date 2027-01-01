# models.py
from datetime import datetime, date
from sqlalchemy import (
    Date, DateTime, Time, Text, Boolean, BigInteger,
    Integer, UniqueConstraint, CheckConstraint
)
from sqlalchemy.dialects.postgresql import CITEXT, UUID
from extensions import db
import uuid


# ── 1. Company ────────────────────────────────────────────────────────────────
class Company(db.Model):
    __tablename__ = "company"

    comp_id      = db.Column(BigInteger, primary_key=True)
    comp_name    = db.Column(Text, nullable=False)
    comp_email   = db.Column(CITEXT, unique=True)
    comp_address = db.Column(Text)
    is_verified  = db.Column(Boolean, nullable=False, default=False)
    plan         = db.Column(Text, nullable=False, default="free")
    plan_expires = db.Column(DateTime, nullable=True)

    # ── Clock-in settings ─────────────────────────────────────────────────
    clock_in_method      = db.Column(Text, nullable=False, default="gps")
    break_duration_mins  = db.Column(Integer, nullable=False, default=30)
    max_breaks_per_shift = db.Column(Integer, nullable=True)
    paid_break           = db.Column(Boolean, nullable=False, default=False)
    gps_radius_meters    = db.Column(Integer, nullable=False, default=100)
    clock_in_pin         = db.Column(Text, nullable=True)
    pin_generated_at     = db.Column(DateTime, nullable=True)

    locations   = db.relationship("Location",   back_populates="company", cascade="all, delete-orphan")
    employments = db.relationship("Employment", back_populates="company", cascade="all, delete-orphan")


# ── 2. Location ───────────────────────────────────────────────────────────────
class Location(db.Model):
    __tablename__ = "location"

    loc_id      = db.Column(BigInteger, primary_key=True)
    comp_id     = db.Column(BigInteger, db.ForeignKey("company.comp_id", ondelete="CASCADE"), nullable=False)
    loc_name    = db.Column(Text, nullable=False)
    loc_address = db.Column(Text)
    timezone    = db.Column(Text, nullable=False, default="UTC")
    loc_lat     = db.Column(db.Float, nullable=True)
    loc_lng     = db.Column(db.Float, nullable=True)

    company     = db.relationship("Company",    back_populates="locations")
    shifts      = db.relationship("Shift",      back_populates="location", cascade="all, delete-orphan")
    employments = db.relationship("Employment", back_populates="location", cascade="all, delete-orphan")


# ── 3. AppUser ────────────────────────────────────────────────────────────────
class AppUser(db.Model):
    __tablename__ = "app_user"

    user_id       = db.Column(BigInteger, primary_key=True)
    username      = db.Column(Text, nullable=False)
    user_email    = db.Column(CITEXT, unique=True, nullable=False)
    user_password = db.Column(Text, nullable=False)
    is_verified   = db.Column(Boolean, nullable=False, default=False)
    display_name  = db.Column(Text)
    push_token    = db.Column(Text, nullable=True)
    created_at    = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    # Only used by the rules engine's minimum-age check (OHSA Reg. 851 s. 4); optional.
    birth_date    = db.Column(Date, nullable=True)

    documents         = db.relationship("UserDocument",    back_populates="user", cascade="all, delete-orphan")
    employments       = db.relationship("Employment",      back_populates="user", cascade="all, delete-orphan",
                                        foreign_keys="Employment.user_id")
    shift_assignments = db.relationship(
        "ShiftAssignment",
        back_populates="user",
        cascade="all, delete-orphan",
        foreign_keys="[ShiftAssignment.user_id]",
    )
    notifications = db.relationship("Notification",  back_populates="user", cascade="all, delete-orphan")
    time_entries  = db.relationship("TimeEntry",     back_populates="user", cascade="all, delete-orphan",
                                    foreign_keys="[TimeEntry.user_id]")


# ── 4. UserDocument ───────────────────────────────────────────────────────────
class UserDocument(db.Model):
    __tablename__ = "user_document"

    doc_id   = db.Column(BigInteger, primary_key=True)
    user_id  = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False)
    comp_id  = db.Column(BigInteger, db.ForeignKey("company.comp_id",  ondelete="CASCADE"), nullable=False)
    doc_name = db.Column(Text, nullable=False)

    user    = db.relationship("AppUser",  back_populates="documents")
    company = db.relationship("Company")


# ── 5. Role ───────────────────────────────────────────────────────────────────
class Role(db.Model):
    __tablename__ = "role"

    role_id     = db.Column(BigInteger, primary_key=True)
    name        = db.Column(Text, nullable=False)
    location_id = db.Column(BigInteger, db.ForeignKey("location.loc_id", ondelete="CASCADE"), nullable=False, index=True)
    is_system   = db.Column(Boolean, nullable=False, default=False)
    created_by  = db.Column(BigInteger, db.ForeignKey("app_user.user_id"), nullable=True)

    employments = db.relationship("Employment", back_populates="role")

    __table_args__ = (
        UniqueConstraint("name", "location_id", name="uq_role_name_location"),
    )


# ── 6. Employment ─────────────────────────────────────────────────────────────
class Employment(db.Model):
    __tablename__ = "employment"

    emp_id      = db.Column(BigInteger, primary_key=True)
    user_id     = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False)
    comp_id     = db.Column(BigInteger, db.ForeignKey("company.comp_id",  ondelete="CASCADE"), nullable=False)
    location_id = db.Column(BigInteger, db.ForeignKey("location.loc_id",  ondelete="SET NULL"), nullable=True)
    role_id     = db.Column(BigInteger, db.ForeignKey("role.role_id"),     nullable=False, index=True)
    status      = db.Column(Text, nullable=False, default="active")
    start_date  = db.Column(Date, nullable=False, default=date.today)
    end_date    = db.Column(Date, nullable=True)
    hourly_rate          = db.Column(db.Numeric(10, 2), nullable=True)
    employment_type      = db.Column(Text, nullable=False, default="full_time")
    max_hours_week       = db.Column(Integer, nullable=True)
    overtime_eligible    = db.Column(Boolean, nullable=False, default=True)
    phone                = db.Column(Text, nullable=True)
    emergency_contact    = db.Column(Text, nullable=True)
    emergency_phone      = db.Column(Text, nullable=True)
    notes                = db.Column(Text, nullable=True)
    # Personal 4-digit clock-in PIN for the store's punch-in tablet: a keyed hash
    # (never the PIN), unique within the company so the tablet knows who it is.
    kiosk_pin_hash       = db.Column(Text, nullable=True, index=True)
    kiosk_pin_set_at     = db.Column(DateTime, nullable=True)
    # The same PIN, encrypted (Fernet, key derived from KIOSK_PIN_SECRET), so the employee can
    # see it on their own profile. Never sent to anyone else. NULL for PINs set before it existed.
    kiosk_pin_encrypted  = db.Column(Text, nullable=True)
    # ── Workforce Rules Engine (docs/rules-engine/) ──
    # Which jurisdiction exemptions apply: standard | manager_supervisor | it_professional.
    labor_classification   = db.Column(Text, nullable=False, default="standard", server_default="standard")
    is_student             = db.Column(Boolean, nullable=False, default=False, server_default=db.false())
    # Written/electronic agreements the employee signed (None = no agreement).
    daily_hours_agreement  = db.Column(db.Numeric(4, 1), nullable=True)    # ESA s. 17(2)
    weekly_hours_agreement = db.Column(db.Numeric(5, 1), nullable=True)    # ESA s. 17(3)
    split_eating_agreement = db.Column(Boolean, nullable=False, default=False, server_default=db.false())  # s. 20(2)
    short_rest_agreement   = db.Column(Boolean, nullable=False, default=False, server_default=db.false())  # s. 18(3)
    # An exempt classification counts only once a manager confirms the duties (O. Reg. 285/01 s. 4, 8)
    classification_basis        = db.Column(Text, nullable=True)
    classification_confirmed_by = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    classification_confirmed_at = db.Column(DateTime(timezone=True), nullable=True)
    # How vacation pay is paid (ESA s. 36), for the public holiday lookback (s. 24(1)(b)).
    # each_pay: paid as it accrues, at vacation_pay_percent of wages; when_taken: paid when vacation
    # is taken (needs a verified record); NULL: unknown, so holiday pay goes to review.
    vacation_pay_method  = db.Column(Text, nullable=True)
    vacation_pay_percent = db.Column(db.Numeric(5, 2), nullable=True)

    user     = db.relationship("AppUser",  back_populates="employments", foreign_keys=[user_id])
    company  = db.relationship("Company",  back_populates="employments")
    location = db.relationship("Location", back_populates="employments")
    role     = db.relationship("Role",     back_populates="employments")
    availabilities = db.relationship(
        "Availability",
        back_populates="employment",
        cascade="all, delete-orphan",
    )


# ── 7. Availability ───────────────────────────────────────────────────────────
class Availability(db.Model):
    __tablename__ = "availability"

    availability_id = db.Column(BigInteger, primary_key=True)
    emp_id          = db.Column(BigInteger, db.ForeignKey("employment.emp_id", ondelete="CASCADE"), nullable=False)
    day_of_week     = db.Column(Text, nullable=False)
    start_time      = db.Column(Time, nullable=False)
    end_time        = db.Column(Time, nullable=False)

    employment = db.relationship("Employment", back_populates="availabilities")

    __table_args__ = (
        CheckConstraint(
            "day_of_week IN ('mon','tue','wed','thu','fri','sat','sun')",
            name="ck_availability_day",
        ),
    )


# ── 8. Shift ──────────────────────────────────────────────────────────────────
class Shift(db.Model):
    __tablename__ = "shift"

    shift_id      = db.Column(BigInteger, primary_key=True)
    location_id   = db.Column(BigInteger, db.ForeignKey("location.loc_id", ondelete="CASCADE"), nullable=False)
    role_id       = db.Column(BigInteger, db.ForeignKey("role.role_id"),    nullable=True)
    start_time    = db.Column(DateTime(timezone=True), nullable=False)
    end_time      = db.Column(DateTime(timezone=True), nullable=False)
    break_minutes = db.Column(Integer, nullable=False, default=0)
    notes         = db.Column(Text, nullable=True)
    status        = db.Column(Text, nullable=False, default="draft")
    created_by_ai = db.Column(Boolean, nullable=False, default=False)
    created_by    = db.Column(BigInteger, db.ForeignKey("app_user.user_id"), nullable=True)
    published_at  = db.Column(DateTime, nullable=True)
    created_at    = db.Column(DateTime, nullable=False, default=datetime.utcnow)

    location     = db.relationship("Location",        back_populates="shifts")
    role         = db.relationship("Role")
    assignments  = db.relationship("ShiftAssignment", back_populates="shift", cascade="all, delete-orphan")
    swaps        = db.relationship("ShiftSwap", back_populates="shift", cascade="all, delete-orphan", foreign_keys="[ShiftSwap.shift_id]")
    time_entries = db.relationship("TimeEntry",       back_populates="shift", cascade="all, delete-orphan")
    breaks       = db.relationship("ShiftBreak", back_populates="shift", cascade="all, delete-orphan",
                                   order_by="ShiftBreak.start_time")

    __table_args__ = (
        CheckConstraint(
            "status IN ('draft','published','cancelled')",
            name="ck_shift_status",
        ),
    )


# ── 8b. ShiftBreak ────────────────────────────────────────────────────────────
class ShiftBreak(db.Model):
    """A *scheduled* break inside a shift (when the break is planned). What was actually
    taken lives in BreakEntry on the time entry; editing one never touches the other.
    Shift.break_minutes stays the total, so labor cost and the AI keep working."""
    __tablename__ = "shift_break"

    break_id   = db.Column(BigInteger, primary_key=True)
    shift_id   = db.Column(BigInteger, db.ForeignKey("shift.shift_id", ondelete="CASCADE"), nullable=False, index=True)
    start_time = db.Column(DateTime(timezone=True), nullable=False)
    end_time   = db.Column(DateTime(timezone=True), nullable=False)

    shift = db.relationship("Shift", back_populates="breaks")


# ── 9. ShiftAssignment ────────────────────────────────────────────────────────
class ShiftAssignment(db.Model):
    __tablename__ = "shift_assignment"

    shift_id    = db.Column(BigInteger, db.ForeignKey("shift.shift_id",   ondelete="CASCADE"), primary_key=True)
    user_id     = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), primary_key=True)
    assigned_at = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    assigned_by = db.Column(BigInteger, db.ForeignKey("app_user.user_id"), nullable=True)
    # Set when someone from another store of the company covers this one shift (a loan):
    # the store they normally work at. Only owners and general managers can arrange it.
    loaned_from_location_id = db.Column(BigInteger, db.ForeignKey("location.loc_id", ondelete="SET NULL"),
                                        nullable=True)

    shift            = db.relationship("Shift",   back_populates="assignments")
    user             = db.relationship("AppUser", back_populates="shift_assignments", foreign_keys=[user_id])
    assigned_by_user = db.relationship("AppUser", foreign_keys=[assigned_by])


# ── 10. ShiftSwap ─────────────────────────────────────────────────────────────
class ShiftSwap(db.Model):
    __tablename__ = "shift_swap"

    swap_id            = db.Column(BigInteger, primary_key=True)
    shift_id           = db.Column(BigInteger, db.ForeignKey("shift.shift_id",   ondelete="CASCADE"), nullable=False)
    requesting_user_id = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False)
    receiving_user_id  = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=True)
    offered_shift_id   = db.Column(BigInteger, db.ForeignKey("shift.shift_id",   ondelete="SET NULL"), nullable=True)
    swap_type          = db.Column(Text, nullable=False, default="open")  # open | targeted
    reason             = db.Column(Text, nullable=True)
    status             = db.Column(Text, nullable=False, default="pending")
    manager_approved   = db.Column(Boolean, nullable=True)
    ai_suggested       = db.Column(Boolean, nullable=False, default=False)
    created_at         = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at         = db.Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    shift           = db.relationship("Shift", back_populates="swaps",      foreign_keys=[shift_id])
    offered_shift   = db.relationship("Shift",                              foreign_keys=[offered_shift_id])
    requesting_user = db.relationship("AppUser", foreign_keys=[requesting_user_id])
    receiving_user  = db.relationship("AppUser", foreign_keys=[receiving_user_id])

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','offer_pending','accepted','rejected','approved','cancelled')",
            name="ck_swap_status",
        ),
        CheckConstraint(
            "swap_type IN ('open','targeted')",
            name="ck_swap_type",
        ),
    )


# ── 11. Notification ──────────────────────────────────────────────────────────
class Notification(db.Model):
    __tablename__ = "notification"

    notif_id   = db.Column(BigInteger, primary_key=True)
    user_id    = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False, index=True)
    notif_type = db.Column(Text, nullable=False)
    title      = db.Column(Text, nullable=False)
    body       = db.Column(Text, nullable=False)
    data       = db.Column(db.JSON, nullable=True)
    is_read    = db.Column(Boolean, nullable=False, default=False)
    sent_push  = db.Column(Boolean, nullable=False, default=False)
    created_at = db.Column(DateTime, nullable=False, default=datetime.utcnow)

    user = db.relationship("AppUser", back_populates="notifications")


# ── 12. TimeEntry ─────────────────────────────────────────────────────────────
class TimeEntry(db.Model):
    __tablename__ = "time_entry"

    entry_id      = db.Column(BigInteger, primary_key=True)
    user_id       = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False, index=True)
    shift_id      = db.Column(BigInteger, db.ForeignKey("shift.shift_id",   ondelete="SET NULL"), nullable=True)
    clock_in      = db.Column(DateTime(timezone=True), nullable=False)
    clock_out     = db.Column(DateTime(timezone=True), nullable=True)
    total_minutes = db.Column(Integer, nullable=True)
    notes         = db.Column(Text, nullable=True)
    created_at    = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    # Last manager correction (the full history is in time_entry_audit).
    corrected_at  = db.Column(DateTime, nullable=True)
    corrected_by  = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    # Who made each punch: employee | kiosk | manager | system (auto punch-out).
    clock_in_source  = db.Column(Text, nullable=True)
    clock_out_source = db.Column(Text, nullable=True)
    auto_punched_out = db.Column(Boolean, nullable=False, default=False, server_default=db.false())
    # Times used for pay when the store rounds punches. NULL = the actual times. The actual
    # clock_in / clock_out are never changed by rounding.
    payable_clock_in  = db.Column(DateTime(timezone=True), nullable=True)
    payable_clock_out = db.Column(DateTime(timezone=True), nullable=True)

    user   = db.relationship("AppUser", back_populates="time_entries", foreign_keys=[user_id])
    shift  = db.relationship("Shift",   back_populates="time_entries")
    breaks = db.relationship(
        "BreakEntry",
        back_populates="time_entry",
        cascade="all, delete-orphan",
        order_by="BreakEntry.break_start",
    )


# ── 13. BreakEntry ────────────────────────────────────────────────────────────
class BreakEntry(db.Model):
    __tablename__ = "break_entry"

    break_id         = db.Column(BigInteger, primary_key=True)
    entry_id         = db.Column(
        BigInteger,
        db.ForeignKey("time_entry.entry_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    break_start      = db.Column(DateTime(timezone=True), nullable=False)
    break_end        = db.Column(DateTime(timezone=True), nullable=True)
    duration_minutes = db.Column(Integer, nullable=True)
    # eating | rest. NULL on breaks recorded before the rules engine: read as eating when 30+
    # minutes, rest otherwise. paid NULL = the company's paid-break setting.
    kind             = db.Column(Text, nullable=True)
    paid             = db.Column(Boolean, nullable=True)

    time_entry = db.relationship("TimeEntry", back_populates="breaks")


# ── 13b. TimeEntryAudit ────────────────────────────────────────────────────────
class TimeEntryAudit(db.Model):
    """Every manager correction to worked time: who, when, what it was, what it became,
    and why. Rows are only ever added."""
    __tablename__ = "time_entry_audit"

    audit_id   = db.Column(BigInteger, primary_key=True)
    entry_id   = db.Column(BigInteger, db.ForeignKey("time_entry.entry_id", ondelete="CASCADE"), nullable=False, index=True)
    break_id   = db.Column(BigInteger, nullable=True)
    changed_by = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    changed_at = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    action     = db.Column(Text, nullable=False)   # clock_in | clock_out | break_added | break_changed | break_removed
    old_value  = db.Column(Text, nullable=True)
    new_value  = db.Column(Text, nullable=True)
    reason     = db.Column(Text, nullable=False)

    changer = db.relationship("AppUser", foreign_keys=[changed_by])


# ── 13c. KioskDevice ──────────────────────────────────────────────────────────
class LaborPolicy(db.Model):
    """One store's labor rules setup: which jurisdiction's rule set applies and the store's own
    choices inside it. The legal numbers live in backend/rules/jurisdictions/, never here."""
    __tablename__ = "labor_policy"

    location_id           = db.Column(BigInteger, db.ForeignKey("location.loc_id", ondelete="CASCADE"), primary_key=True)
    jurisdiction          = db.Column(Text, nullable=False, default="CA-ON")
    week_start_day        = db.Column(Integer, nullable=False, default=0)      # 0 = Monday (the schedule's week)
    regular_workday_hours = db.Column(db.Numeric(4, 1), nullable=True)         # if longer than 8 (ESA s. 17(1)(a))
    workplace_type        = db.Column(Text, nullable=False, default="other")   # other | factory | logging
    # ── Attendance (minutes; defaults keep ProShifts' original ±15-minute windows) ──
    early_clock_in_minutes  = db.Column(Integer, nullable=False, default=15, server_default="15")
    late_clock_in_minutes   = db.Column(Integer, nullable=False, default=15, server_default="15")
    early_clock_out_minutes = db.Column(Integer, nullable=False, default=15, server_default="15")
    late_clock_out_minutes  = db.Column(Integer, nullable=False, default=15, server_default="15")
    late_grace_minutes      = db.Column(Integer, nullable=False, default=5, server_default="5")
    missed_clock_in_minutes = db.Column(Integer, nullable=False, default=15, server_default="15")
    auto_punch_out_minutes  = db.Column(Integer, nullable=True)                 # after scheduled end; NULL = off
    rounding_minutes        = db.Column(Integer, nullable=False, default=0, server_default="0")  # 0 = off
    break_reminder_minutes  = db.Column(Integer, nullable=False, default=30, server_default="30")
    # ── Pay periods ──
    pay_frequency         = db.Column(Text, nullable=False, default="biweekly", server_default="biweekly")  # weekly | biweekly
    pay_period_anchor     = db.Column(Date, nullable=True)   # the first day of any one period; NULL = default
    # From this date ProShifts holds complete time and pay records for this store. Earlier lookback
    # days need a verified earnings record (public holiday pay, ESA s. 24); NULL = not set yet.
    holiday_history_start = db.Column(Date, nullable=True)
    updated_by            = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    updated_at            = db.Column(DateTime, nullable=False, default=datetime.utcnow)


class ComplianceAudit(db.Model):
    """Every change to a store's labor policy or an employee's classification and agreements:
    who, when, before, after. Rows are only ever added."""
    __tablename__ = "compliance_audit"

    audit_id    = db.Column(BigInteger, primary_key=True)
    comp_id     = db.Column(BigInteger, db.ForeignKey("company.comp_id", ondelete="CASCADE"), nullable=False, index=True)
    location_id = db.Column(BigInteger, db.ForeignKey("location.loc_id", ondelete="SET NULL"), nullable=True)
    subject     = db.Column(Text, nullable=False)        # policy | classification
    subject_id  = db.Column(BigInteger, nullable=False)  # location_id or emp_id
    changed_by  = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    changed_at  = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    old_value   = db.Column(db.JSON, nullable=True)
    new_value   = db.Column(db.JSON, nullable=False)


class AttendanceException(db.Model):
    """Something about attendance a manager should look at: a late arrival, a missed punch, an
    auto punch-out, a missed eating period. One row per event (dedupe_key), so a job that runs
    every minute never records or notifies the same thing twice."""
    __tablename__ = "attendance_exception"

    exception_id  = db.Column(BigInteger, primary_key=True)
    comp_id       = db.Column(BigInteger, db.ForeignKey("company.comp_id", ondelete="CASCADE"), nullable=False, index=True)
    location_id   = db.Column(BigInteger, db.ForeignKey("location.loc_id", ondelete="CASCADE"), nullable=True, index=True)
    user_id       = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False, index=True)
    shift_id      = db.Column(BigInteger, db.ForeignKey("shift.shift_id", ondelete="SET NULL"), nullable=True)
    entry_id      = db.Column(BigInteger, db.ForeignKey("time_entry.entry_id", ondelete="SET NULL"), nullable=True)
    kind          = db.Column(Text, nullable=False)
    severity      = db.Column(Text, nullable=False, default="warning")
    occurred_on   = db.Column(Date, nullable=False)          # store-local date
    minutes       = db.Column(Integer, nullable=True)
    details       = db.Column(db.JSON, nullable=True)
    status        = db.Column(Text, nullable=False, default="open")   # open | acknowledged | resolved | dismissed
    resolved_by   = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    resolved_at   = db.Column(DateTime, nullable=True)
    resolution_note = db.Column(Text, nullable=True)
    history       = db.Column(db.JSON, nullable=True)        # every status change: who, when, from, to, note
    dedupe_key    = db.Column(Text, nullable=False, unique=True)
    created_at    = db.Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (
        CheckConstraint("status IN ('open','acknowledged','resolved','dismissed')", name="ck_attendance_exception_status"),
    )


class PayPeriod(db.Model):
    """One store's pay period: open while timesheets are reviewed, closed once approved (time in
    it can then no longer be corrected), reopened only by an owner with a reason."""
    __tablename__ = "pay_period"

    period_id   = db.Column(BigInteger, primary_key=True)
    location_id = db.Column(BigInteger, db.ForeignKey("location.loc_id", ondelete="CASCADE"), nullable=False, index=True)
    start_date  = db.Column(Date, nullable=False)       # store-local, inclusive
    end_date    = db.Column(Date, nullable=False)       # store-local, inclusive
    status      = db.Column(Text, nullable=False, default="open")   # open | closed
    closed_by   = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    closed_at   = db.Column(DateTime, nullable=True)
    history     = db.Column(db.JSON, nullable=True)     # closes, reopens (who, when, why), reminders sent

    __table_args__ = (
        UniqueConstraint("location_id", "start_date", name="uq_pay_period_location_start"),
        CheckConstraint("status IN ('open','closed')", name="ck_pay_period_status"),
    )


class TimesheetApproval(db.Model):
    """A manager's approval of one employee's timesheet for one pay period, with the numbers
    frozen at that moment (snapshot), so the export always matches what was approved."""
    __tablename__ = "timesheet_approval"

    approval_id = db.Column(BigInteger, primary_key=True)
    period_id   = db.Column(BigInteger, db.ForeignKey("pay_period.period_id", ondelete="CASCADE"), nullable=False, index=True)
    user_id     = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False)
    approved_by = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    approved_at = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    snapshot    = db.Column(db.JSON, nullable=False)

    __table_args__ = (UniqueConstraint("period_id", "user_id", name="uq_timesheet_approval_period_user"),)


class HolidayEntitlement(db.Model):
    """One employee's Ontario public holiday under one employer (ESA Part X): the facts a reviewer
    established, the decision, the substitute day, and, once a pay period is approved, the frozen
    result. One row per employer, employee and holiday, whatever the number of stores."""
    __tablename__ = "holiday_entitlement"

    ent_id          = db.Column(BigInteger, primary_key=True)
    comp_id         = db.Column(BigInteger, db.ForeignKey("company.comp_id", ondelete="CASCADE"), nullable=False, index=True)
    user_id         = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="RESTRICT"), nullable=False, index=True)
    pay_location_id = db.Column(BigInteger, db.ForeignKey("location.loc_id", ondelete="RESTRICT"), nullable=False, index=True)
    holiday_date    = db.Column(Date, nullable=False)
    holiday_name    = db.Column(Text, nullable=False)
    facts           = db.Column(db.JSON, nullable=False, default=dict)
    decided_by      = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    decided_at      = db.Column(DateTime, nullable=True)
    history         = db.Column(db.JSON, nullable=False, default=list)
    # Substitute day (ss. 27-30): the day, when the written statement was actually given, and an
    # electronic or written agreement (made before the holiday) extending the limit to 12 months.
    substitute_date          = db.Column(Date, nullable=True)
    statement_given_on       = db.Column(Date, nullable=True)
    extension_agreement_date = db.Column(Date, nullable=True)
    # A payroll provider's calculation, used instead of ProShifts' when recorded.
    external_amount    = db.Column(db.Numeric(10, 2), nullable=True)
    external_reference = db.Column(Text, nullable=True)
    external_by        = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    external_at        = db.Column(DateTime, nullable=True)
    # M7.1: the provider amount is public holiday pay only, paid on this date (default: the holiday)
    # at the pay store; hours worked on the holiday are paid as the provider says (premium | regular).
    external_pay_date        = db.Column(Date, nullable=True)
    external_hours_treatment = db.Column(Text, nullable=True)
    # Frozen when the pay period that pays each part is approved; cleared on unapproval.
    holiday_period_id    = db.Column(BigInteger, db.ForeignKey("pay_period.period_id", ondelete="SET NULL"), nullable=True)
    substitute_period_id = db.Column(BigInteger, db.ForeignKey("pay_period.period_id", ondelete="SET NULL"), nullable=True)
    frozen     = db.Column(db.JSON, nullable=True)
    created_at = db.Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("comp_id", "user_id", "holiday_date", name="uq_holiday_entitlement"),
                      db.Index("ix_holiday_entitlement_pay_store_date", "pay_location_id", "holiday_date"))


class PayrollExport(db.Model):
    """Review Jan 1 (P01): every payroll CSV produced for a closed pay period, kept as issued.
    A repeat export with identical content returns the stored file; a different one (after a
    reopen) is the next version and names the version it replaces. `obligations` lists each
    holiday payment in the file by its stable obligation id (entitlement:part) and amount."""
    __tablename__ = "payroll_export"

    export_id   = db.Column(BigInteger, primary_key=True)
    period_id   = db.Column(BigInteger, db.ForeignKey("pay_period.period_id", ondelete="RESTRICT"), nullable=False, index=True)
    version     = db.Column(db.Integer, nullable=False)
    replaces_id = db.Column(BigInteger, db.ForeignKey("payroll_export.export_id", ondelete="RESTRICT"), nullable=True)
    filename    = db.Column(Text, nullable=False)
    body_sha256 = db.Column(Text, nullable=False)       # content without the version columns
    sha256      = db.Column(Text, nullable=False)       # the file exactly as issued
    content     = db.Column(Text, nullable=False)
    obligations = db.Column(db.JSON, nullable=False, default=list)
    created_by  = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    created_at  = db.Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("period_id", "version", name="uq_payroll_export_version"),)


class HolidaySettlement(db.Model):
    """Review Jan 1 (P01): confirmation that a holiday payment in an export was actually paid,
    with the provider's reference or a documented external settlement. Never deleted: a reversal
    is recorded on the row. One active settlement per obligation (entitlement, part)."""
    __tablename__ = "holiday_settlement"

    settle_id      = db.Column(BigInteger, primary_key=True)
    ent_id         = db.Column(BigInteger, db.ForeignKey("holiday_entitlement.ent_id", ondelete="RESTRICT"), nullable=False, index=True)
    part           = db.Column(Text, nullable=False)
    export_id      = db.Column(BigInteger, db.ForeignKey("payroll_export.export_id", ondelete="RESTRICT"), nullable=False)
    period_id      = db.Column(BigInteger, db.ForeignKey("pay_period.period_id", ondelete="RESTRICT"), nullable=False)
    amount         = db.Column(db.Numeric(10, 2), nullable=True)
    reference      = db.Column(Text, nullable=True)
    note           = db.Column(Text, nullable=True)
    settled_on     = db.Column(Date, nullable=False)
    recorded_by    = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    recorded_at    = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    reversed_at    = db.Column(DateTime, nullable=True)
    reversed_by    = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    reversed_reason = db.Column(Text, nullable=True)

    __table_args__ = (CheckConstraint("part IN ('holiday','substitute')", name="ck_holiday_settlement_part"),
                      CheckConstraint("reference IS NOT NULL OR note IS NOT NULL", name="ck_holiday_settlement_evidence"))


class PayrollStoreAssignment(db.Model):
    """M7.1: the store whose pay periods carry an employee's public holiday pay, for employees with
    jobs at more than one store of the same employer. Effective-dated and never deleted: a new
    assignment ends the one before it, so past holidays keep the store that applied then."""
    __tablename__ = "payroll_store_assignment"

    assign_id      = db.Column(BigInteger, primary_key=True)
    comp_id        = db.Column(BigInteger, db.ForeignKey("company.comp_id", ondelete="CASCADE"), nullable=False, index=True)
    user_id        = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="RESTRICT"), nullable=False, index=True)
    location_id    = db.Column(BigInteger, db.ForeignKey("location.loc_id", ondelete="RESTRICT"), nullable=False)
    effective_from = db.Column(Date, nullable=False)
    effective_to   = db.Column(Date, nullable=True)
    note           = db.Column(Text, nullable=True)
    set_by         = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    set_at         = db.Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("comp_id", "user_id", "effective_from", name="uq_payroll_store_from"),
                      CheckConstraint("effective_to is null or effective_to >= effective_from",
                                      name="ck_payroll_store_dates"))


class HolidayEarningsRecord(db.Model):
    """Verified earnings ProShifts doesn't hold itself, for the public holiday lookback: regular
    wages and vacation pay for days before ProShifts kept records (kind "earnings"), or vacation pay
    paid when vacation was taken (kind "vacation_pay"). Each needs an external reference (the payroll
    record). Never deleted: voided with a reason, so totals can be traced."""
    __tablename__ = "holiday_earnings_record"

    record_id          = db.Column(BigInteger, primary_key=True)
    comp_id            = db.Column(BigInteger, db.ForeignKey("company.comp_id", ondelete="CASCADE"), nullable=False, index=True)
    user_id            = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="RESTRICT"), nullable=False, index=True)
    kind               = db.Column(Text, nullable=False)         # earnings | vacation_pay
    start_date         = db.Column(Date, nullable=False)
    end_date           = db.Column(Date, nullable=False)
    regular_wages      = db.Column(db.Numeric(12, 2), nullable=True)   # NULL for vacation_pay records
    vacation_pay       = db.Column(db.Numeric(12, 2), nullable=False)
    external_reference = db.Column(Text, nullable=False)
    note               = db.Column(Text, nullable=True)
    recorded_by        = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    recorded_at        = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    voided_by          = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    voided_at          = db.Column(DateTime, nullable=True)
    void_reason        = db.Column(Text, nullable=True)

    __table_args__ = (CheckConstraint("kind in ('earnings', 'vacation_pay')", name="ck_holiday_earnings_kind"),
                      CheckConstraint("end_date >= start_date", name="ck_holiday_earnings_dates"),
                      CheckConstraint("vacation_pay >= 0 and (regular_wages is null or regular_wages >= 0)",
                                      name="ck_holiday_earnings_nonneg"))


class KioskDevice(db.Model):
    """A punch-in tablet a manager set up at a location. Staff don't sign in on it: the
    device token (stored hashed) says which location it is."""
    __tablename__ = "kiosk_device"

    device_id       = db.Column(BigInteger, primary_key=True)
    location_id     = db.Column(BigInteger, db.ForeignKey("location.loc_id", ondelete="CASCADE"), nullable=False, index=True)
    name            = db.Column(Text, nullable=False)
    token_hash      = db.Column(db.String(64), nullable=False, unique=True)
    created_by      = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    created_at      = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    last_seen_at    = db.Column(DateTime, nullable=True)
    revoked_at      = db.Column(DateTime, nullable=True)
    failed_attempts = db.Column(Integer, nullable=False, default=0)
    locked_until    = db.Column(DateTime, nullable=True)

    location = db.relationship("Location")


class KioskSetupCode(db.Model):
    """A one-time code a manager makes on their own phone or computer and types on the
    tablet, so the tablet never needs anyone's login. Stored hashed; 10 minutes; one use."""
    __tablename__ = "kiosk_setup_code"

    code_id     = db.Column(BigInteger, primary_key=True)
    code_hash   = db.Column(db.String(64), nullable=False, unique=True)
    location_id = db.Column(BigInteger, db.ForeignKey("location.loc_id", ondelete="CASCADE"), nullable=False)
    name        = db.Column(Text, nullable=False)
    created_by  = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    created_at  = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at  = db.Column(DateTime, nullable=False)
    used_at     = db.Column(DateTime, nullable=True)


class AutoSchedule(db.Model):
    """A location's "auto-schedule": every week at weekday/publish_time (store time), next
    week's schedule is published on its own: a copy of this week with the same people, or,
    when next week already has shifts, those shifts as they are. Off unless turned on."""
    __tablename__ = "auto_schedule"

    location_id   = db.Column(BigInteger, db.ForeignKey("location.loc_id", ondelete="CASCADE"), primary_key=True)
    enabled       = db.Column(Boolean, nullable=False, default=False)
    weekday       = db.Column(Integer, nullable=False, default=3)        # 0 = Monday … 6 = Sunday
    publish_time  = db.Column(db.String(5), nullable=False, default="17:00")  # HH:MM, store time
    # Runs only count from here, so turning it on (or moving the time) never fires for a
    # moment that has already passed.
    active_since  = db.Column(DateTime(timezone=True), nullable=True)
    last_run_week = db.Column(db.Date, nullable=True)                    # Monday of the week it last published
    updated_by    = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    updated_at    = db.Column(DateTime, nullable=False, default=datetime.utcnow)

    location = db.relationship("Location")


class ScheduledPublish(db.Model):
    """One week's schedule set to publish by itself at publish_at. source "manual" is a
    manager's "publish later"; "auto" is a record of an auto-schedule run."""
    __tablename__ = "scheduled_publish"

    publish_id  = db.Column(BigInteger, primary_key=True)
    location_id = db.Column(BigInteger, db.ForeignKey("location.loc_id", ondelete="CASCADE"), nullable=False, index=True)
    week_start  = db.Column(db.Date, nullable=False)
    publish_at  = db.Column(DateTime(timezone=True), nullable=False, index=True)
    source      = db.Column(Text, nullable=False, default="manual")
    status      = db.Column(Text, nullable=False, default="pending")
    created_by  = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True)
    created_at  = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    finished_at = db.Column(DateTime(timezone=True), nullable=True)
    result      = db.Column(db.JSON, nullable=True)   # what happened: counts, who was left off, or why it failed

    __table_args__ = (
        CheckConstraint("source IN ('manual','auto')", name="ck_scheduled_publish_source"),
        CheckConstraint("status IN ('pending','done','failed','cancelled')", name="ck_scheduled_publish_status"),
        db.Index("uq_scheduled_publish_pending_week", "location_id", "week_start", unique=True,
                 postgresql_where=db.text("status = 'pending'")),
    )


# ── 14. OnboardingInvite ──────────────────────────────────────────────────────
class OnboardingInvite(db.Model):
    __tablename__ = "onboarding_invite"

    form_id     = db.Column(BigInteger, primary_key=True)
    comp_id     = db.Column(BigInteger, db.ForeignKey("company.comp_id",  ondelete="CASCADE"), nullable=False)
    location_id = db.Column(BigInteger, db.ForeignKey("location.loc_id",  ondelete="SET NULL"), nullable=True)
    email       = db.Column(CITEXT, nullable=False)
    status      = db.Column(Text, nullable=False, default="pending")

    company  = db.relationship("Company")
    location = db.relationship("Location")


# ── 15. PasswordResetToken ────────────────────────────────────────────────────
class PasswordResetToken(db.Model):
    __tablename__ = "password_reset_token"

    id         = db.Column(BigInteger, primary_key=True)
    user_id    = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
    created_at = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at = db.Column(DateTime, nullable=False)
    used_at    = db.Column(DateTime, nullable=True)

    user = db.relationship("AppUser", backref=db.backref("password_reset_tokens", lazy="dynamic"))


# ── 16. TokenBlacklist ────────────────────────────────────────────────────────
class TokenBlacklist(db.Model):
    __tablename__ = "token_blacklist"

    id         = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    jti        = db.Column(db.String(64), unique=True, nullable=False, index=True)
    user_id    = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False, index=True)
    token_type = db.Column(db.String(16), nullable=False)
    created_at = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at = db.Column(DateTime, nullable=True)
    revoked_at = db.Column(DateTime, nullable=False, default=datetime.utcnow)


# ── 17. EmailVerificationToken ────────────────────────────────────────────────
class EmailVerificationToken(db.Model):
    __tablename__ = "email_verification_token"

    id         = db.Column(BigInteger, primary_key=True)
    user_id    = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
    created_at = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at = db.Column(DateTime, nullable=False)
    used_at    = db.Column(DateTime, nullable=True)

    user = db.relationship("AppUser", backref=db.backref("email_verification_tokens", lazy="dynamic"))
    
    
# ── 18. ShiftDrop ─────────────────────────────────────────────────────────────
class ShiftDrop(db.Model):
    __tablename__ = "shift_drop"

    drop_id    = db.Column(BigInteger, primary_key=True)
    shift_id   = db.Column(BigInteger, db.ForeignKey("shift.shift_id",   ondelete="CASCADE"), nullable=False)
    user_id    = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False)
    reason     = db.Column(Text, nullable=True)
    status     = db.Column(Text, nullable=False, default="pending")
    created_at = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    shift = db.relationship("Shift")
    user  = db.relationship("AppUser")

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','approved','rejected','cancelled')",
            name="ck_drop_status",
        ),
    )
    
    
# ── 19. TimeOffRequest ────────────────────────────────────────────────────────
class TimeOffRequest(db.Model):
    __tablename__ = "time_off_request"

    request_id    = db.Column(BigInteger, primary_key=True)
    user_id       = db.Column(BigInteger, db.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False)
    comp_id       = db.Column(BigInteger, db.ForeignKey("company.comp_id",  ondelete="CASCADE"), nullable=False)
    start_date    = db.Column(Date, nullable=False)
    end_date      = db.Column(Date, nullable=False)
    request_type  = db.Column(Text, nullable=False, default="vacation")
    reason        = db.Column(Text, nullable=True)
    status        = db.Column(Text, nullable=False, default="pending")
    manager_notes = db.Column(Text, nullable=True)
    created_at    = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at    = db.Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    user    = db.relationship("AppUser")
    company = db.relationship("Company")

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','approved','rejected','cancelled')",
            name="ck_timeoff_status",
        ),
        CheckConstraint(
            "request_type IN ('vacation','sick','personal','other')",
            name="ck_timeoff_type",
        ),
    )
    
# ── 20. Channel ───────────────────────────────────────────────────────────────
class Channel(db.Model):
    __tablename__ = "channel"

    channel_id   = db.Column(BigInteger, primary_key=True)
    name         = db.Column(Text, nullable=False)
    channel_type = db.Column(Text, nullable=False, default="general")
    location_id  = db.Column(BigInteger, db.ForeignKey("location.loc_id",   ondelete="CASCADE"),  nullable=True)
    created_by   = db.Column(BigInteger, db.ForeignKey("app_user.user_id",  ondelete="SET NULL"), nullable=True)
    role_id      = db.Column(BigInteger, db.ForeignKey("role.role_id",      ondelete="CASCADE"),  nullable=True)
    shift_id     = db.Column(BigInteger, db.ForeignKey("shift.shift_id",    ondelete="CASCADE"),  nullable=True)
    is_broadcast = db.Column(Boolean, nullable=False, default=False)
    description  = db.Column(Text, nullable=True)
    created_at   = db.Column(DateTime, nullable=False, default=datetime.utcnow)

    location = db.relationship("Location")
    creator  = db.relationship("AppUser",  foreign_keys=[created_by])
    role     = db.relationship("Role")
    shift    = db.relationship("Shift",    foreign_keys=[shift_id])
    members  = db.relationship("ChannelMember", back_populates="channel", cascade="all, delete-orphan")
    messages = db.relationship("Message",       back_populates="channel", cascade="all, delete-orphan",
                               order_by="Message.created_at")

    __table_args__ = (
        CheckConstraint(
            "channel_type IN ('general','role','group','direct','broadcast','shift')",
            name="ck_channel_type",
        ),
    )


# ── 21. ChannelMember ─────────────────────────────────────────────────────────
class ChannelMember(db.Model):
    __tablename__ = "channel_member"

    channel_id   = db.Column(BigInteger, db.ForeignKey("channel.channel_id",  ondelete="CASCADE"), primary_key=True)
    user_id      = db.Column(BigInteger, db.ForeignKey("app_user.user_id",    ondelete="CASCADE"), primary_key=True)
    is_admin     = db.Column(Boolean,  nullable=False, default=False)
    joined_at    = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    last_read_at = db.Column(DateTime, nullable=True)

    channel = db.relationship("Channel", back_populates="members")
    user    = db.relationship("AppUser")


# ── 22. Message ───────────────────────────────────────────────────────────────
class Message(db.Model):
    __tablename__ = "message"

    message_id  = db.Column(BigInteger, primary_key=True)
    channel_id  = db.Column(BigInteger, db.ForeignKey("channel.channel_id", ondelete="CASCADE"),  nullable=False)
    sender_id   = db.Column(BigInteger, db.ForeignKey("app_user.user_id",   ondelete="SET NULL"), nullable=True)
    content     = db.Column(Text,     nullable=False)
    is_pinned   = db.Column(Boolean,  nullable=False, default=False)
    reply_to_id = db.Column(BigInteger, db.ForeignKey("message.message_id", ondelete="SET NULL"), nullable=True)
    is_deleted  = db.Column(Boolean,  nullable=False, default=False)
    created_at  = db.Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at  = db.Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    channel   = db.relationship("Channel",  back_populates="messages")
    sender    = db.relationship("AppUser",  foreign_keys=[sender_id])
    reply_to  = db.relationship("Message",  remote_side=[message_id], foreign_keys=[reply_to_id])
    reads     = db.relationship("MessageRead",     back_populates="message", cascade="all, delete-orphan")
    reactions = db.relationship("MessageReaction", back_populates="message", cascade="all, delete-orphan")


# ── 23. MessageRead ───────────────────────────────────────────────────────────
class MessageRead(db.Model):
    __tablename__ = "message_read"

    message_id = db.Column(BigInteger, db.ForeignKey("message.message_id", ondelete="CASCADE"), primary_key=True)
    user_id    = db.Column(BigInteger, db.ForeignKey("app_user.user_id",   ondelete="CASCADE"), primary_key=True)
    read_at    = db.Column(DateTime, nullable=False, default=datetime.utcnow)

    message = db.relationship("Message", back_populates="reads")
    user    = db.relationship("AppUser")


# ── 24. MessageReaction ───────────────────────────────────────────────────────
class MessageReaction(db.Model):
    __tablename__ = "message_reaction"

    reaction_id = db.Column(BigInteger, primary_key=True)
    message_id  = db.Column(BigInteger, db.ForeignKey("message.message_id", ondelete="CASCADE"), nullable=False)
    user_id     = db.Column(BigInteger, db.ForeignKey("app_user.user_id",   ondelete="CASCADE"), nullable=False)
    emoji       = db.Column(Text, nullable=False)
    created_at  = db.Column(DateTime, nullable=False, default=datetime.utcnow)

    message = db.relationship("Message", back_populates="reactions")
    user    = db.relationship("AppUser")

    __table_args__ = (
        db.UniqueConstraint("message_id", "user_id", "emoji", name="uq_reaction"),
    )