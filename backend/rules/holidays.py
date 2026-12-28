"""Ontario public holidays (ESA Part X): the calendar, the lookback window, the money, and the
decision of what is owed. Pure functions only: no database, no clock, no I/O. The service layer
(services/holiday_service.py) gathers the facts and evidence; this module decides and computes.

Sources (checked Dec 23, 2026):
- ESA s. 1(1) "public holiday", "regular wages", "premium pay"; ss. 24-32.
  https://www.ontario.ca/laws/statute/00e41
- Policy and Interpretation Manual, Part I (Canada Day on a Sunday = July 2, via the federal
  Holidays Act and Legislation Act, 2006 s. 88(4); overnight shifts belong to the day they began
  unless another reasonable policy is applied consistently) and Part X (formula, last-and-first
  rule, ss. 27-32).
- Your guide to the ESA: Public holidays (agreements may be electronic or written).
ProShifts supports compliance; it is not legal advice.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Dict, List, Optional, Tuple

CENT = Decimal("0.01")
DIVISOR = Decimal(20)                  # ESA s. 24(1)
PREMIUM_MULTIPLIER = Decimal("1.5")    # ESA s. 24(2): at least 1.5 times the regular rate
SUBSTITUTE_MONTHS = 3                  # ss. 27(3)(a), 28(3)(a), 29(2), 30(3)
SUBSTITUTE_MONTHS_AGREED = 12          # with an electronic or written agreement

SOURCE_GUIDE = "https://www.ontario.ca/document/your-guide-employment-standards-act-0/public-holidays"
SOURCE_PIM_X = "https://www.ontario.ca/document/employment-standard-act-policy-and-interpretation-manual/part-x-public-holidays"
SOURCE_PIM_I = "https://ontario.ca/document/employment-standard-act-policy-and-interpretation-manual/part-i-definitions"
SOURCE_ESA = "https://www.ontario.ca/laws/statute/00e41"


def money(x) -> Decimal:
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


# ── Calendar ────────────────────────────────────────────────────────────────────────────────

def _easter(year: int) -> date:
    """Gregorian Easter Sunday (anonymous Gregorian algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month, day = divmod(h + l_ - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _nth_weekday(year, month, weekday, n):
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def ontario_holidays(year: int) -> Dict[date, str]:
    """The nine ESA public holidays of a year (ESA s. 1(1)). Only Canada Day moves (to July 2 when
    July 1 is a Sunday). No other holiday moves for a weekend: a holiday on a non-working day is
    handled per employee with a substitute day (s. 29), never by shifting the calendar."""
    canada = date(year, 7, 1)
    if canada.weekday() == 6:
        canada = date(year, 7, 2)
    may25 = date(year, 5, 25)
    victoria = may25 - timedelta(days=(may25.weekday() - 0) % 7 or 7)   # Monday before May 25
    return {
        date(year, 1, 1): "New Year's Day",
        _nth_weekday(year, 2, 0, 3): "Family Day",
        _easter(year) - timedelta(days=2): "Good Friday",
        victoria: "Victoria Day",
        canada: "Canada Day",
        _nth_weekday(year, 9, 0, 1): "Labour Day",
        _nth_weekday(year, 10, 0, 2): "Thanksgiving Day",
        date(year, 12, 25): "Christmas Day",
        date(year, 12, 26): "Boxing Day",
    }


def holidays_between(lo: date, hi: date) -> List[Tuple[date, str]]:
    out = []
    for y in range(lo.year, hi.year + 1):
        out += [(d, n) for d, n in ontario_holidays(y).items() if lo <= d <= hi]
    return sorted(out)


def holiday_name(d: date) -> Optional[str]:
    return ontario_holidays(d.year).get(d)


# ── Windows and deadlines ───────────────────────────────────────────────────────────────────

def week_start_of(d: date, week_start_day: int) -> date:
    return d - timedelta(days=(d.weekday() - week_start_day) % 7)


def lookback_window(day: date, week_start_day: int) -> Tuple[date, date]:
    """The four complete work weeks before the work week containing `day` (ESA s. 24(1)(a)).
    For a substitute day, `day` is the substitute day (Part X: "four work weeks before the work
    week containing the substitute day")."""
    ws = week_start_of(day, week_start_day)
    return ws - timedelta(days=28), ws - timedelta(days=1)


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    last = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)).day
    return date(y, m, min(d.day, last))


def substitute_deadline(holiday: date, extension_agreed_before_holiday: bool) -> date:
    return add_months(holiday, SUBSTITUTE_MONTHS_AGREED if extension_agreed_before_holiday else SUBSTITUTE_MONTHS)


# ── Money ───────────────────────────────────────────────────────────────────────────────────

def public_holiday_pay(regular_wages: Decimal, vacation_pay: Decimal) -> Decimal:
    """(regular wages earned + vacation pay payable in the window) / 20, to the cent. The divisor
    stays 20 for a recent hire (Part X; the "divide by days worked" rule was the repealed 2018
    formula)."""
    return money((Decimal(regular_wages) + Decimal(vacation_pay)) / DIVISOR)


def premium_pay(minutes: Decimal, rate: Decimal) -> Decimal:
    """1.5 times the regular rate for each hour worked on the holiday. This INCLUDES the base wage:
    those hours are not paid again at the regular rate (s. 24(2))."""
    return money(Decimal(minutes) / Decimal(60) * Decimal(rate) * PREMIUM_MULTIPLIER)


# ── The decision ────────────────────────────────────────────────────────────────────────────

# Facts a reviewer establishes (a role title, an empty schedule or a published shift can't):
#   ordinary_working_day   bool | None    s. 26 vs s. 29
#   on_vacation            bool | None
#   leave_or_layoff        bool           pregnancy/parental leave or lay-off: s. 29(2.1)
#   part_x_exempt          bool           with exemption_basis (O. Reg. 285/01 s. 9 etc.)
#   room_and_board         bool           hospitality special rules: not supported, review
#   work_arrangement       "none" | "required" (s. 28 operation) | "agreed" (s. 27 / s. 30)
#   work_agreement_date    date | None    electronic or written agreement to work, before the holiday
#   compensation           "premium" | "substitute" | None   (s. 28: employer's selection)
#   premium_agreement_date date | None    s. 27(2)(b) / s. 30(2)(b) agreement for PH pay + premium
#   pay_instead_agreement_date date|None  s. 29(3): PH pay instead of a substitute day
#   qualification          "met" | "reasonable_cause" | "failed" | None   last-and-first (s. 26(2), 27(4), 28(4))
#   holiday_work           "completed" | "reasonable_cause" | "no_reasonable_cause" | None
# Evidence the service computes:
#   worked_minutes_on_holiday, scheduled_minutes_on_holiday, last_first ("met"|"pending"|"unclear"|"none")

PATHS = {
    "S26_DAY_OFF": ("Public holiday pay for the day off", "ESA s. 26(1), s. 24(1)"),
    "S29_SUBSTITUTE": ("Substitute day off with public holiday pay", "ESA s. 29(1), (1.1), (2)"),
    "S29_PAY_INSTEAD": ("Public holiday pay instead of a substitute day (agreement)", "ESA s. 29(3)"),
    "S29_LEAVE_LAYOFF": ("Public holiday pay (on pregnancy/parental leave or lay-off)", "ESA s. 29(2.1)"),
    "S28_PREMIUM": ("Required to work: public holiday pay plus premium pay (employer's choice)", "ESA s. 28(2)(b), s. 24"),
    "S28_SUBSTITUTE": ("Required to work: regular wages plus a substitute day (employer's choice)", "ESA s. 28(2)(a)"),
    "S27_PREMIUM": ("Agreed to work: public holiday pay plus premium pay (agreement)", "ESA s. 27(2)(b)"),
    "S27_SUBSTITUTE": ("Agreed to work: regular wages plus a substitute day", "ESA s. 27(2)(a)"),
    "S30_PREMIUM": ("Agreed to work a non-working day: public holiday pay plus premium pay", "ESA s. 30(2)(b)"),
    "S30_SUBSTITUTE": ("Agreed to work a non-working day: regular wages plus a substitute day", "ESA s. 30(2)(a)"),
    "PREMIUM_ONLY": ("Premium pay only for hours actually worked (failed without reasonable cause)",
                     "ESA s. 27(4), 28(4), 30(4); Part X"),
    "NOT_QUALIFIED": ("No public holiday pay: failed the last-and-first rule without reasonable cause", "ESA s. 26(2)"),
    "NOT_AN_EMPLOYEE": ("No public holiday pay: not an employee (an owner, shareholder or director without an "
                        "employment relationship)", "ESA s. 1 \"employee\", s. 3"),
    "NOT_QUALIFIED_S29": ("No substitute day or public holiday pay: failed the last-and-first rule without reasonable cause",
                          "ESA s. 29(4)"),
    "NO_WORK_NO_CAUSE": ("No entitlement: agreed or required holiday shift not worked, without reasonable cause",
                         "ESA s. 27(4), 28(4), 30(4)"),
    "EXEMPT": ("Not covered by Part X (exemption recorded)", "O. Reg. 285/01"),
}


@dataclass
class Decision:
    status: str                       # "ready" | "needs_review" | "not_owed"
    path: Optional[str] = None
    label: str = ""
    legal_basis: str = ""
    holiday_pay: bool = False         # public holiday pay anchored to the holiday itself
    substitute: bool = False          # a substitute day with public holiday pay (anchored to that day)
    premium_hours: bool = False       # holiday hours paid at 1.5x (excluded from overtime, s. 31)
    regular_hours: bool = False       # holiday hours paid at the regular rate (count toward overtime)
    missing: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def as_dict(self):
        return {k: getattr(self, k) for k in ("status", "path", "label", "legal_basis", "holiday_pay",
                                                "substitute", "premium_hours", "regular_hours", "missing", "notes")}


def _set(d: Decision, path: str, **flags):
    d.path = path
    d.label, d.legal_basis = PATHS[path]
    for k, v in flags.items():
        setattr(d, k, v)
    return d


def _before(dt: Optional[date], holiday: date) -> bool:
    return dt is not None and dt < holiday


def decide(holiday: date, facts: dict, evidence: dict) -> Decision:
    """What is owed for one employee, one employer, one holiday. Never denies pay on missing
    evidence: anything unknown is `needs_review` with the specific missing fact."""
    d = Decision(status="needs_review")
    f = facts or {}
    worked = float(evidence.get("worked_minutes_on_holiday") or 0)

    # R12: an app role is a permission, not an employment fact. Someone recorded only as an owner
    # may be an employee or not; that is established, never assumed.
    if f.get("is_employee") is False:
        d.status = "not_owed"
        return _set(d, "NOT_AN_EMPLOYEE")
    if f.get("is_employee") is None and evidence.get("employee_status_unknown"):
        d.missing.append("This person is recorded only as an owner. Are they an employee of this business under the "
                         "ESA (employed and paid wages for their work), not only an owner, shareholder or director? "
                         "Record yes or no, with the basis in the note.")
        return d

    if f.get("part_x_exempt"):
        if not (f.get("exemption_basis") or "").strip():
            d.missing.append("Record the legal basis for the Part X exemption.")
            return d
        d.status = "not_owed"
        return _set(d, "EXEMPT")
    if f.get("room_and_board"):
        d.missing.append("Room and board: Ontario special rules for qualifying hospitality staff are not supported. "
                         "Have the payroll provider calculate this one and record the result.")
        return d
    if f.get("leave_or_layoff"):
        # s. 29(4) applies to s. 29(2.1): the last regularly scheduled day before the leave or lay-off
        # and the first after it (guide: Lydia). The schedule around the holiday can't show that, so
        # only the reviewer's answer counts.
        qual = f.get("qualification")
        if qual is None:
            d.missing.append("Last-and-first rule (s. 29(4)): did the employee work their last scheduled day before "
                             "the leave or lay-off and their first after it, or have reasonable cause?")
            return d
        if qual == "failed":
            d.status = "not_owed"
            return _set(d, "NOT_QUALIFIED_S29")
        d.status = "ready"
        return _set(d, "S29_LEAVE_LAYOFF", holiday_pay=True)

    owd, vac = f.get("ordinary_working_day"), f.get("on_vacation")
    if owd is None:
        d.missing.append("Is the holiday ordinarily a working day for this employee? (confirm; a schedule alone can't decide it)")
    if vac is None:
        d.missing.append("Is the employee on vacation that day?")
    arrangement = f.get("work_arrangement")
    if arrangement is None:
        d.missing.append("Was work on the holiday required (s. 28), agreed (s. 27 / s. 30), or neither?")
    if d.missing:
        return d

    working_day = bool(owd) and not bool(vac)
    if arrangement == "none" and worked > 0:
        d.missing.append(f"{worked / 60:.2f} hours were worked on the holiday, but no requirement or agreement to work is recorded.")
        return d
    if arrangement == "required" and not working_day:
        d.missing.append("Work can only be required under s. 28 on an ordinary working day outside vacation. "
                         "Record an agreement to work (s. 30) instead.")
        return d
    if arrangement == "agreed" and not _before(f.get("work_agreement_date"), holiday):
        d.missing.append("Record the electronic or written agreement to work and its date (it must be made before the holiday).")
        return d

    qual = f.get("qualification") or (evidence.get("last_first") if evidence.get("last_first") == "met" else None)

    # ── No work on the holiday ──────────────────────────────────────────────────────────────
    if arrangement == "none":
        if working_day:
            if qual is None:
                d.missing.append(_last_first_question(evidence))
                return d
            if qual == "failed":
                d.status = "not_owed"
                return _set(d, "NOT_QUALIFIED")
            d.status = "ready"
            return _set(d, "S26_DAY_OFF", holiday_pay=True)
        # non-working day or vacation (s. 29). s. 29(4): no entitlement under s. 29(1), (2.1) or (3)
        # if the employee fails the last-and-first rule without reasonable cause. Eligibility is
        # decided once, at the original holiday; the substitute day isn't tested again.
        if qual is None:
            d.missing.append(_last_first_question(evidence))
            return d
        if qual == "failed":
            d.status = "not_owed"
            return _set(d, "NOT_QUALIFIED_S29")
        if _before(f.get("pay_instead_agreement_date"), holiday) or f.get("pay_instead_agreement_date"):
            d.status = "ready"
            return _set(d, "S29_PAY_INSTEAD", holiday_pay=True)
        d.status = "ready"
        return _set(d, "S29_SUBSTITUTE", substitute=True)

    # ── Work required or agreed ─────────────────────────────────────────────────────────────
    comp = f.get("compensation")
    if arrangement == "required":
        if comp not in ("premium", "substitute"):
            d.missing.append("Record the employer's selection under s. 28(2): regular wages plus a substitute day, "
                             "or public holiday pay plus premium pay.")
            return d
        base = "S28_PREMIUM" if comp == "premium" else "S28_SUBSTITUTE"
    else:
        prefix = "S27" if working_day else "S30"
        if comp == "premium":
            if not f.get("premium_agreement_date"):
                d.missing.append("Public holiday pay plus premium pay needs an electronic or written agreement "
                                 f"(s. {'27(2)(b)' if working_day else '30(2)(b)'}). Record it, or use the substitute day.")
                return d
            base = f"{prefix}_PREMIUM"
        else:
            base = f"{prefix}_SUBSTITUTE"
            if comp is None:
                d.notes.append("No premium agreement recorded: the default is regular wages plus a substitute day.")

    work = f.get("holiday_work")
    scheduled = float(evidence.get("scheduled_minutes_on_holiday") or 0)
    if work is None:
        # Only a full shift counts automatically (guide: the employee must work "all of" it). Any
        # shortfall, or hours with no schedule to compare against, goes to the reviewer; it is
        # never denied automatically.
        if scheduled > 0 and worked >= scheduled:
            work = "completed"
        elif scheduled > 0 and evidence.get("holiday_shift_ended") is False:
            d.missing.append("The holiday shift hasn't happened yet. After it, confirm it was fully worked "
                             "(or record reasonable cause).")
            return d
        else:
            d.missing.append("The agreed or required holiday shift was not fully worked "
                             f"({worked / 60:.2f} of {scheduled / 60:.2f} hours). Record whether there was reasonable cause.")
            return d
    if qual is None:
        d.missing.append(_last_first_question(evidence))
        return d

    if qual == "failed" or work == "no_reasonable_cause":
        if worked > 0:
            d.status = "ready"
            return _set(d, "PREMIUM_ONLY", premium_hours=True)
        d.status = "not_owed"
        return _set(d, "NO_WORK_NO_CAUSE")

    premium = base.endswith("PREMIUM")
    d.status = "ready"
    return _set(d, base, holiday_pay=premium, premium_hours=premium,
                substitute=not premium, regular_hours=not premium)


def plan(holiday: date, facts: dict, evidence: dict) -> Decision:
    """The arrangement as planned, before attendance is known: the same decision with the
    last-and-first rule and the holiday shift assumed to go as scheduled. Used to prepare
    substitute-day terms and the written statement (which must be given before the holiday)
    and to classify holiday hours; never to pay anything."""
    f = dict(facts or {})
    if f.get("qualification") is None:
        f["qualification"] = "met"
    ev = dict(evidence or {})
    if f.get("holiday_work") is None and f.get("work_arrangement") in ("required", "agreed"):
        f["holiday_work"] = "completed"
        ev["worked_minutes_on_holiday"] = max(float(ev.get("worked_minutes_on_holiday") or 0),
                                              float(ev.get("scheduled_minutes_on_holiday") or 0))
    return decide(holiday, f, ev)


def _last_first_question(evidence) -> str:
    lf = evidence.get("last_first")
    detail = {"pending": "the first regularly scheduled day after the holiday hasn't happened yet",
              "unclear": "a punch is missing or short on the last day before or first day after",
              "unassigned": "a punch on the last or first day has no shift, so its store isn't known",
              "none": "no regularly scheduled day was found before or after"}.get(lf, "not yet checked")
    return ("Last-and-first rule: confirm the employee worked the last regularly scheduled day before and the "
            f"first after, or had reasonable cause ({detail}). Missing punches alone never deny pay.")
