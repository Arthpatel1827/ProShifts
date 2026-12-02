# rules/jurisdictions/ontario.py
"""Ontario (CA-ON). The only place Ontario's numbers live.

Every value is checked against the official source named beside it (read Dec 1, 2026; re-audited
Dec 2, 2026);
docs/rules-engine/ONTARIO_RULES.md has the full table. A new minimum wage or a changed rule is
a NEW version appended to VERSIONS with its effective date: old versions stay, so a past pay
period is always evaluated against the rules in force then.
"""
from dataclasses import replace
from datetime import date
from decimal import Decimal

from rules.jurisdictions.base import RuleSet, Source

ESA = "https://www.ontario.ca/laws/statute/00e41"
REG_285 = "https://www.ontario.ca/laws/regulation/010285"
GUIDE_HOURS = "https://www.ontario.ca/document/your-guide-employment-standards-act-0/hours-work"
GUIDE_OT = "https://www.ontario.ca/document/your-guide-employment-standards-act-0/overtime-pay"
GUIDE_MW = "https://www.ontario.ca/document/your-guide-employment-standards-act-0/minimum-wage"
MIN_AGE = "https://www.ontario.ca/page/minimum-age-work"

SOURCES = {
    "ON.OT.WEEKLY": Source("ESA s. 22(1): overtime after 44 hours in a work week at 1.5 times the regular rate", GUIDE_OT),
    "ON.OT.PROJECTED": Source("ESA s. 22(1): overtime after 44 hours in a work week", GUIDE_OT),
    "ON.HOURS.DAILY": Source("ESA s. 17(1)(a), 17(2): 8 hours a day or the regular workday, unless agreed", GUIDE_HOURS),
    "ON.HOURS.WEEKLY": Source("ESA s. 17(1)(b), 17(3): 48 hours a week, unless agreed", GUIDE_HOURS),
    "ON.REST.DAILY": Source("ESA s. 18(1): 11 consecutive hours free from work in each day", GUIDE_HOURS),
    "ON.REST.BETWEEN": Source("ESA s. 18(3): 8 hours free between shifts, unless the shifts total 13 hours or less, or by agreement", GUIDE_HOURS),
    "ON.REST.WEEKLY": Source("ESA s. 18(4): 24 consecutive hours free each work week, or 48 in every two work weeks", GUIDE_HOURS),
    "ON.EAT.PERIOD": Source("ESA s. 20: a 30-minute eating period so no more than 5 consecutive hours are worked without one", GUIDE_HOURS),
    "ON.PAY.MIN_WAGE": Source("ESA s. 23 and s. 23.1: minimum wage rates", GUIDE_MW),
    "ON.PAY.STUDENT_HOURS": Source("ESA s. 23.1(1): student rate for students under 18 whose weekly hours do not exceed 28, or who work during a school holiday", GUIDE_MW),
    "ON.PAY.STUDENT_AGE": Source("ESA s. 23.1(1): the student rate is for students under 18 years of age", GUIDE_MW),
    "ON.CLASS.REVIEW": Source("O. Reg. 285/01 s. 4(1)(b), 8(b): exempt only if the work is supervisory or managerial in character "
                              "and other tasks are irregular or exceptional; s. 4(3)(b), 8(l): IT professionals as defined in s. 1", REG_285),
    "ON.PAY.THREE_HOUR": Source("ESA s. 21.2: three hours' pay when required to report and working less than three hours", GUIDE_MW),
    "ON.AGE.MINIMUM": Source("OHSA, R.R.O. 1990, Reg. 851, s. 4(1): minimum working age", MIN_AGE),
}

# Who is exempt from what (O. Reg. 285/01 s. 4 and s. 8; ontario.ca "Industries and jobs with
# exemptions": managers and supervisors keep eating periods, IT professionals do not).
_HOURS_RULES = {"ON.HOURS.DAILY", "ON.HOURS.WEEKLY", "ON.REST.DAILY", "ON.REST.BETWEEN", "ON.REST.WEEKLY"}
EXEMPTIONS = {
    "standard": frozenset(),
    "manager_supervisor": frozenset(_HOURS_RULES | {"ON.OT.WEEKLY", "ON.OT.PROJECTED"}),
    "it_professional": frozenset(_HOURS_RULES | {"ON.OT.WEEKLY", "ON.OT.PROJECTED", "ON.EAT.PERIOD"}),
}

BASE = RuleSet(
    code="CA-ON",
    name="Ontario",
    version="2025-10-01",
    effective_from=date(2025, 10, 1),
    overtime_threshold_hours=44,
    overtime_multiplier=Decimal("1.5"),
    daily_limit_hours=8,
    weekly_limit_hours=48,
    daily_rest_hours=11,
    between_shifts_hours=8,
    between_shifts_exempt_total_hours=13,
    weekly_rest_hours=24,
    biweekly_rest_hours=48,
    eating_after_hours=5,
    eating_minutes=30,
    three_hour_minimum=3,
    general_min_wage=Decimal("17.60"),
    student_min_wage=Decimal("16.60"),                       # Oct 1, 2025 – Sep 30, 2026
    student_max_weekly_hours=28,
    min_age={"other": 14, "factory": 15, "logging": 16},
    exemptions=EXEMPTIONS,
    sources=SOURCES,
    default_week_start_day=6,      # ESA s. 1: Sunday to Saturday unless the employer sets one
)

VERSIONS = [
    BASE,
    # Ontario minimum wage from Oct 1, 2026: general $17.95, student $16.90 (ontario.ca, news release).
    replace(BASE, version="2026-10-01", effective_from=date(2026, 10, 1),
            general_min_wage=Decimal("17.95"), student_min_wage=Decimal("16.90")),
]
