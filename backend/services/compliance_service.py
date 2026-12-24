# services/compliance_service.py
"""Workforce Rules Engine, database side: store labor policy, employee classifications and
agreements, and evaluating real worked time with the pure engine in rules/.

Permissions (utils/roles.py): Supervisors and up at the store see results; Managers and up
(APPROVER_ROLES) change a store's policy or an employee's classification; an employee sees only
their own results. Every change is written to compliance_audit.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from extensions import db
from models import (AppUser, ComplianceAudit, Employment, LaborPolicy, Location, Shift, ShiftAssignment,
                    TimeEntry)
from rules.engine import evaluate_week, work_week_start
from rules.jurisdictions import available, get_ruleset
from rules.types import CLASSIFICATIONS, BreakFact, EmployeeFacts, PlannedShift, PolicyFacts, WorkFact
from utils import timezones as tzu
from utils.roles import APPROVER_ROLES, MANAGER_ROLES

WORKPLACE_TYPES = ("other", "factory", "logging")
LEGACY_EATING_MINUTES = 30     # untyped breaks this long or longer are read as eating periods


# The legal test each exemption rests on (O. Reg. 285/01), shown to whoever confirms it.
DUTIES_TEST = {
    "manager_supervisor": ("Exempt only if this person's work is supervisory or managerial in character, and any "
                           "non-supervisory or non-managerial tasks are done only on an irregular or exceptional basis "
                           "(O. Reg. 285/01 s. 4(1)(b), 8(b)). A title alone is not enough: a supervisor who regularly "
                           "works the line, the cash or the floor does not qualify."),
    "it_professional": ("Exempt only if this person is an information technology professional as defined in "
                        "O. Reg. 285/01 s. 1: working on the investigation, analysis, design, development, implementation, "
                        "operation or management of computer-based information systems, applying specialized knowledge "
                        "and professional judgment (s. 4(3)(b), 8(l)). Help with a POS or tablet does not qualify."),
}

def _role(emp) -> str:
    return (emp.role.name if emp and emp.role else "").lower()


def _employment_at(user_id, location_id):
    return Employment.query.filter_by(user_id=user_id, location_id=location_id, status="active").first()


def assert_can_view(user_id, location_id):
    if _role(_employment_at(user_id, location_id)) not in MANAGER_ROLES:
        raise PermissionError("Supervisor or above at this store required")


def assert_can_change(user_id, location_id):
    if _role(_employment_at(user_id, location_id)) not in APPROVER_ROLES:
        raise PermissionError("Manager or above at this store required")


def _num(value, name, lo, hi):
    if value in (None, ""):
        return None
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name} must be a number")
    if not (lo <= d <= hi):
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return d


class ComplianceService:

    # ── Rules (read-only, for explanations in the apps) ──────────────────────────
    @staticmethod
    def rules(jurisdiction="CA-ON", on=None):
        rs = get_ruleset(jurisdiction, on or tzu.utc_now().date())
        return {
            "jurisdiction": rs.code, "name": rs.name, "version": rs.version,
            "effective_from": rs.effective_from.isoformat(), "available": available(),
            "numbers": {"overtime_after_hours": rs.overtime_threshold_hours,
                        "overtime_multiplier": str(rs.overtime_multiplier),
                        "daily_limit_hours": rs.daily_limit_hours, "weekly_limit_hours": rs.weekly_limit_hours,
                        "daily_rest_hours": rs.daily_rest_hours, "between_shifts_hours": rs.between_shifts_hours,
                        "weekly_rest_hours": rs.weekly_rest_hours, "biweekly_rest_hours": rs.biweekly_rest_hours,
                        "eating_after_hours": rs.eating_after_hours, "eating_minutes": rs.eating_minutes,
                        "general_min_wage": str(rs.general_min_wage), "student_min_wage": str(rs.student_min_wage),
                        "min_age": dict(rs.min_age)},
            "rules": [{"code": code, "source": src.citation, "url": src.url,
                       "exempt": sorted(c for c, ex in rs.exemptions.items() if code in ex)}
                      for code, src in rs.sources.items()],
            "classifications": list(CLASSIFICATIONS),
            "disclaimer": "ProShifts flags records against these rules to help you review them. It is not legal advice.",
        }

    # ── Store labor policy ───────────────────────────────────────────────────────
    def get_policy(self, *, caller_user_id, location_id):
        assert_can_view(caller_user_id, location_id)
        return self._policy_dict(location_id)

    def update_policy(self, *, caller_user_id, location_id, data):
        assert_can_change(caller_user_id, location_id)
        loc = Location.query.get(location_id)
        row = LaborPolicy.query.get(location_id)
        before = self._policy_dict(location_id) if row else None
        row = row or LaborPolicy(location_id=location_id)
        if "jurisdiction" in data:
            if data["jurisdiction"] not in {j["code"] for j in available()}:
                raise ValueError("Unknown jurisdiction")
            row.jurisdiction = data["jurisdiction"]
        if "week_start_day" in data:
            try:
                wd = int(data["week_start_day"])
            except (TypeError, ValueError):
                raise ValueError("week_start_day must be 0 (Monday) to 6 (Sunday)")
            if not 0 <= wd <= 6:
                raise ValueError("week_start_day must be 0 (Monday) to 6 (Sunday)")
            row.week_start_day = wd
        if "regular_workday_hours" in data:
            row.regular_workday_hours = _num(data["regular_workday_hours"], "regular_workday_hours", 8, 24)
        if "workplace_type" in data:
            if data["workplace_type"] not in WORKPLACE_TYPES:
                raise ValueError(f"workplace_type must be one of {', '.join(WORKPLACE_TYPES)}")
            row.workplace_type = data["workplace_type"]
        from services.attendance_service import validate_policy_fields
        for key, value in validate_policy_fields(data).items():
            setattr(row, key, value)
        from services.pay_period_service import PayPeriodService
        for key, value in PayPeriodService.validate_settings(data).items():
            setattr(row, key, value)
        row.jurisdiction = row.jurisdiction or "CA-ON"
        row.week_start_day = 0 if row.week_start_day is None else row.week_start_day
        row.workplace_type = row.workplace_type or "other"
        row.updated_by, row.updated_at = caller_user_id, datetime.utcnow()
        db.session.add(row)
        db.session.flush()
        after = self._policy_dict(location_id)
        db.session.add(ComplianceAudit(comp_id=loc.comp_id, location_id=location_id, subject="policy",
                                       subject_id=location_id, changed_by=caller_user_id,
                                       old_value=before, new_value=after))
        db.session.commit()
        return after

    @staticmethod
    def policy_facts(location_id) -> PolicyFacts:
        row = LaborPolicy.query.get(location_id)
        if not row:
            return PolicyFacts()
        return PolicyFacts(jurisdiction=row.jurisdiction, week_start_day=row.week_start_day,
                           regular_workday_hours=float(row.regular_workday_hours) if row.regular_workday_hours else None,
                           workplace_type=row.workplace_type)

    def _policy_dict(self, location_id):
        p = self.policy_facts(location_id)
        row = LaborPolicy.query.get(location_id)
        from services.attendance_service import ROUNDING_NOTE, policy as attendance_policy
        att = attendance_policy(location_id)
        return {"location_id": location_id, "configured": row is not None, "jurisdiction": p.jurisdiction,
                "week_start_day": p.week_start_day, "regular_workday_hours": p.regular_workday_hours,
                "workplace_type": p.workplace_type, "timezone": str(tzu.location_tz_by_id(location_id)),
                "attendance": att, "rounding_note": ROUNDING_NOTE if att["rounding_minutes"] else None,
                "pay_frequency": (row.pay_frequency if row else None) or "biweekly",
                "pay_period_anchor": row.pay_period_anchor.isoformat() if row and row.pay_period_anchor else None,
                "holiday_history_start": row.holiday_history_start.isoformat() if row and row.holiday_history_start else None}

    # ── Employee classification and agreements ──────────────────────────────────
    _CLASS_FIELDS = ("labor_classification", "is_student", "daily_hours_agreement", "weekly_hours_agreement",
                     "split_eating_agreement", "short_rest_agreement", "overtime_eligible", "birth_date",
                     "vacation_pay_method", "vacation_pay_percent")

    def get_classification(self, *, caller_user_id, emp_id):
        emp = Employment.query.get(emp_id)
        if not emp:
            raise LookupError("Employee not found")
        if emp.user_id != caller_user_id:
            assert_can_view(caller_user_id, emp.location_id)
            # Birth dates are personal: only the employee and owners/GMs/managers see them.
            return self._class_dict(emp, show_birth_date=_role(_employment_at(caller_user_id, emp.location_id)) in APPROVER_ROLES)
        return self._class_dict(emp)

    def update_classification(self, *, caller_user_id, emp_id, data):
        emp = Employment.query.get(emp_id)
        if not emp:
            raise LookupError("Employee not found")
        assert_can_change(caller_user_id, emp.location_id)
        before = self._class_dict(emp)
        if "labor_classification" in data:
            if data["labor_classification"] not in CLASSIFICATIONS:
                raise ValueError(f"labor_classification must be one of {', '.join(CLASSIFICATIONS)}")
            new_cls = data["labor_classification"]
            if new_cls == "standard":
                emp.classification_basis = None
                emp.classification_confirmed_by = emp.classification_confirmed_at = None
            elif new_cls != (emp.labor_classification or "standard") or data.get("duties_confirmed"):
                # A title is not an exemption: the duties test must be confirmed, with the reason.
                basis = (data.get("duties_basis") or "").strip()
                if not data.get("duties_confirmed"):
                    raise ValueError(DUTIES_TEST[new_cls] + " Tick the confirmation to save this exemption.")
                if len(basis) < 20:
                    raise ValueError("Describe what this person actually does (at least 20 characters) to save this exemption.")
                emp.classification_basis = basis[:2000]
                emp.classification_confirmed_by = caller_user_id
                emp.classification_confirmed_at = datetime.now(timezone.utc)
            emp.labor_classification = new_cls
        for flag in ("is_student", "split_eating_agreement", "short_rest_agreement", "overtime_eligible"):
            if flag in data:
                emp.__setattr__(flag, bool(data[flag]))
        if "daily_hours_agreement" in data:
            emp.daily_hours_agreement = _num(data["daily_hours_agreement"], "daily_hours_agreement", 8, 24)
        if "weekly_hours_agreement" in data:
            emp.weekly_hours_agreement = _num(data["weekly_hours_agreement"], "weekly_hours_agreement", 48, 168)
        if "vacation_pay_method" in data:
            if data["vacation_pay_method"] not in (None, "", "each_pay", "when_taken"):
                raise ValueError("vacation_pay_method must be each_pay or when_taken")
            emp.vacation_pay_method = data["vacation_pay_method"] or None
        if "vacation_pay_percent" in data:
            # ESA s. 35.2: at least 4% (6% after five years); never assumed, always entered.
            emp.vacation_pay_percent = _num(data["vacation_pay_percent"], "vacation_pay_percent", 4, 20)
        if "birth_date" in data:
            bd = tzu.parse_date(data["birth_date"]) if data["birth_date"] else None
            if data["birth_date"] and not bd:
                raise ValueError("birth_date must be YYYY-MM-DD")
            if bd and bd > date.today():
                raise ValueError("birth_date can't be in the future")
            emp.user.birth_date = bd
        after = self._class_dict(emp)
        db.session.add(ComplianceAudit(comp_id=emp.comp_id, location_id=emp.location_id, subject="classification",
                                       subject_id=emp.emp_id, changed_by=caller_user_id,
                                       old_value=before, new_value=after))
        db.session.commit()
        return after

    @staticmethod
    def _class_dict(emp, show_birth_date=True):
        f = lambda v: float(v) if v is not None else None  # noqa: E731
        bd = emp.user.birth_date if emp.user else None
        cls = emp.labor_classification or "standard"
        return {"emp_id": emp.emp_id, "user_id": emp.user_id,
                "classification_confirmed": cls == "standard" or emp.classification_confirmed_at is not None,
                "classification_basis": emp.classification_basis,
                "classification_confirmed_by": emp.classification_confirmed_by,
                "classification_confirmed_at": emp.classification_confirmed_at.isoformat() if emp.classification_confirmed_at else None,
                "duties_test": DUTIES_TEST.get(cls),
                "is_minor": (None if bd is None else (date.today().year - bd.year
                                                       - ((date.today().month, date.today().day) < (bd.month, bd.day))) < 18),
                "labor_classification": emp.labor_classification or "standard",
                "is_student": bool(emp.is_student), "overtime_eligible": bool(emp.overtime_eligible),
                "daily_hours_agreement": f(emp.daily_hours_agreement),
                "weekly_hours_agreement": f(emp.weekly_hours_agreement),
                "split_eating_agreement": bool(emp.split_eating_agreement),
                "short_rest_agreement": bool(emp.short_rest_agreement),
                "vacation_pay_method": emp.vacation_pay_method,
                "vacation_pay_percent": f(emp.vacation_pay_percent),
                "birth_date": (bd.isoformat() if bd else None) if show_birth_date else None}

    # ── Facts from the database ──────────────────────────────────────────────────
    @staticmethod
    def employee_facts(emp) -> EmployeeFacts:
        f = lambda v: float(v) if v is not None else None  # noqa: E731
        claimed = emp.labor_classification or "standard"
        confirmed = claimed == "standard" or emp.classification_confirmed_at is not None
        return EmployeeFacts(
            user_id=emp.user_id, classification=claimed if confirmed else "standard",
            unconfirmed_classification=None if confirmed else claimed,
            overtime_eligible=bool(emp.overtime_eligible), is_student=bool(emp.is_student),
            birth_date=emp.user.birth_date if emp.user else None, hourly_rate=emp.hourly_rate,
            daily_hours_agreement=f(emp.daily_hours_agreement), weekly_hours_agreement=f(emp.weekly_hours_agreement),
            split_eating_agreement=bool(emp.split_eating_agreement), short_rest_agreement=bool(emp.short_rest_agreement))

    @staticmethod
    def work_facts(user_id, comp_id, lo, hi, mark_premium=True):
        """Finished time entries for this employer overlapping [lo, hi). Hours at every store of
        the same employer count together (ESA Policy Manual, Part VIII). Entries worked on an
        Ontario public holiday and paid at premium are marked (ESA s. 31; services/holiday_service)."""
        from models import Company
        rates = {e.location_id: e.hourly_rate for e in
                 Employment.query.filter_by(user_id=user_id, comp_id=comp_id).all()}
        own_companies = {e.comp_id for e in Employment.query.filter_by(user_id=user_id).all()}
        paid_default = bool((Company.query.get(comp_id).paid_break) if Company.query.get(comp_id) else False)
        rows = (TimeEntry.query.filter(TimeEntry.user_id == user_id, TimeEntry.clock_out.isnot(None),
                                       TimeEntry.clock_out > lo, TimeEntry.clock_in < hi)
                .order_by(TimeEntry.clock_in).all())
        out = []
        for t in rows:
            loc = t.shift.location if t.shift else None
            if loc is not None and loc.comp_id != comp_id:
                continue
            if loc is None and own_companies != {comp_id}:
                continue          # no shift and the person works for another employer too: can't tell
            breaks = []
            for b in t.breaks:
                if b.break_end is None:
                    continue
                mins = (tzu.as_aware_utc(b.break_end) - tzu.as_aware_utc(b.break_start)).total_seconds() / 60
                kind = b.kind or ("eating" if mins >= LEGACY_EATING_MINUTES else "rest")
                paid = b.paid if b.paid is not None else (paid_default if kind == "eating" else True)
                breaks.append(BreakFact(tzu.as_aware_utc(b.break_start), tzu.as_aware_utc(b.break_end), kind, paid))
            out.append(WorkFact(entry_id=t.entry_id, start=tzu.as_aware_utc(t.clock_in), end=tzu.as_aware_utc(t.clock_out),
                                breaks=tuple(breaks), shift_id=t.shift_id,
                                location_id=loc.loc_id if loc else None,
                                hourly_rate=rates.get(loc.loc_id) if loc else None))
        if mark_premium and out:
            from dataclasses import replace as _replace
            from services.holiday_service import HolidayService
            ids = HolidayService().premium_entry_ids(user_id, comp_id, out)
            if ids:
                out = [_replace(f, premium=True) if f.entry_id in ids else f for f in out]
        return out

    @staticmethod
    def planned_facts(user_id, comp_id, lo, hi, now):
        rows = (Shift.query.join(ShiftAssignment, ShiftAssignment.shift_id == Shift.shift_id)
                .join(Location, Location.loc_id == Shift.location_id)
                .filter(ShiftAssignment.user_id == user_id, Location.comp_id == comp_id,
                        Shift.status == "published", Shift.start_time >= max(lo, now), Shift.start_time < hi).all())
        return [PlannedShift(tzu.as_aware_utc(s.start_time), tzu.as_aware_utc(s.end_time), float(s.break_minutes or 0))
                for s in rows]

    def evaluate_employee(self, emp, location_id, week_start: date, now=None):
        """One employee's week, judged with the store's policy and time zone."""
        now = now or tzu.utc_now()
        policy = self.policy_facts(location_id)
        tz = tzu.location_tz_by_id(location_id)
        ws = work_week_start(week_start, policy.week_start_day)
        from rules.engine import week_bounds
        lo, hi = week_bounds(ws, tz)
        entries = self.work_facts(emp.user_id, emp.comp_id, lo - timedelta(days=8), hi + timedelta(days=1))
        history = self.work_facts(emp.user_id, emp.comp_id, lo - timedelta(days=28), lo)
        planned = self.planned_facts(emp.user_id, emp.comp_id, lo, hi, now)
        result = evaluate_week(employee=self.employee_facts(emp), policy=policy, tz=tz, week_start=ws,
                               entries=entries, history=history, planned=planned, now=now)
        out = result.as_dict()
        out["emp_id"], out["name"] = emp.emp_id, (emp.user.display_name or emp.user.username) if emp.user else None
        out["classification"] = emp.labor_classification or "standard"
        return out

    # ── Evaluate ────────────────────────────────────────────────────────────────
    def evaluate(self, *, caller_user_id, location_id, week_start, user_id=None):
        day = tzu.parse_date(week_start) if week_start else tzu.local_today(tzu.location_tz_by_id(location_id))
        if not day:
            raise ValueError("week_start must be YYYY-MM-DD")
        if user_id is not None and int(user_id) == caller_user_id:
            emp = _employment_at(caller_user_id, location_id)
            if not emp:
                raise PermissionError("Not an employee at this store")
            emps = [emp]
        else:
            assert_can_view(caller_user_id, location_id)
            q = Employment.query.filter_by(location_id=location_id, status="active")
            if user_id is not None:
                q = q.filter_by(user_id=int(user_id))
            emps = q.all()
            if user_id is not None and not emps:
                raise LookupError("Employee not found at this store")
        results = [self.evaluate_employee(e, location_id, day) for e in emps]
        results.sort(key=lambda r: (-len([f for f in r["findings"] if f["severity"] == "exception"]), r["name"] or ""))
        counts = {s: sum(1 for r in results for f in r["findings"] if f["severity"] == s)
                  for s in ("exception", "warning", "info")}
        first = results[0] if results else None
        return {"location_id": location_id, "week_start": first["week_start"] if first else None,
                "policy": self._policy_dict(location_id), "counts": counts, "employees": results,
                "disclaimer": "Checked against Ontario's Employment Standards Act to help you review records. Not legal advice."}

    def my_week(self, *, user_id, week_start=None):
        emp = (Employment.query.filter_by(user_id=user_id, status="active")
               .order_by(Employment.emp_id).first())
        if not emp or not emp.location_id:
            raise LookupError("No active job found")
        day = tzu.parse_date(week_start) if week_start else tzu.local_today(tzu.location_tz_by_id(emp.location_id))
        if not day:
            raise ValueError("week_start must be YYYY-MM-DD")
        return self.evaluate_employee(emp, emp.location_id, day)
