# rules/types.py
"""Plain facts in, plain results out. The engine never touches the database, so the same facts
always give the same result: that is what makes a closed pay period reproducible and testable."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

# Employee classifications a store can assign. What each one is exempt from is decided by the
# jurisdiction's rule set, never here.
CLASSIFICATIONS = ("standard", "manager_supervisor", "it_professional")

SEVERITIES = ("exception", "warning", "info")


@dataclass(frozen=True)
class BreakFact:
    start: datetime          # aware
    end: datetime            # aware
    kind: str                # "eating" | "rest"
    paid: bool

    @property
    def minutes(self) -> float:
        return max((self.end - self.start).total_seconds() / 60, 0.0)


@dataclass(frozen=True)
class WorkFact:
    """One finished time entry: clock-in to clock-out with its breaks."""
    entry_id: int
    start: datetime          # aware
    end: datetime            # aware
    breaks: tuple = ()       # BreakFact, sorted
    shift_id: Optional[int] = None
    location_id: Optional[int] = None
    hourly_rate: Optional[Decimal] = None
    # Worked on an Ontario public holiday and paid at premium (1.5x): not counted toward the
    # overtime threshold (ESA s. 31), still counted for hours-of-work limits and rest.
    premium: bool = False


@dataclass(frozen=True)
class EmployeeFacts:
    user_id: int
    classification: str = "standard"
    overtime_eligible: bool = True
    is_student: bool = False
    birth_date: Optional[date] = None
    hourly_rate: Optional[Decimal] = None
    daily_hours_agreement: Optional[float] = None    # agreed max hours in a day (ESA s. 17(2))
    weekly_hours_agreement: Optional[float] = None   # agreed max hours in a week (ESA s. 17(3))
    split_eating_agreement: bool = False             # two eating periods totalling 30 (ESA s. 20(2))
    short_rest_agreement: bool = False               # under 8 hours between shifts (ESA s. 18(3))
    # An exempt classification someone chose but nobody has confirmed against the duties test.
    # `classification` is then "standard" (the law's default) and this holds what was claimed.
    unconfirmed_classification: Optional[str] = None


@dataclass(frozen=True)
class PolicyFacts:
    jurisdiction: str = "CA-ON"
    week_start_day: int = 0                 # 0 = Monday … 6 = Sunday, store time
    regular_workday_hours: Optional[float] = None
    workplace_type: str = "other"           # other | factory | logging (minimum age)


@dataclass(frozen=True)
class PlannedShift:
    """A shift still to be worked this week (for projected overtime warnings)."""
    start: datetime
    end: datetime
    break_minutes: float = 0.0


@dataclass
class Finding:
    code: str
    severity: str
    title: str
    detail: str
    date: str                       # store-local YYYY-MM-DD the finding belongs to
    source: str                     # citation
    source_url: str
    entry_ids: list = field(default_factory=list)
    facts: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"code": self.code, "severity": self.severity, "title": self.title, "detail": self.detail,
                "date": self.date, "source": self.source, "source_url": self.source_url,
                "entry_ids": list(self.entry_ids), "facts": dict(self.facts)}


@dataclass
class WeekResult:
    user_id: int
    week_start: str
    week_end: str
    jurisdiction: str
    ruleset_version: str
    worked_minutes: float = 0.0          # hours of work under the Act (eating periods out)
    payable_minutes: float = 0.0         # worked + paid eating periods
    eating_minutes: float = 0.0
    paid_eating_minutes: float = 0.0
    rest_break_minutes: float = 0.0
    regular_minutes: float = 0.0
    overtime_minutes: float = 0.0
    premium_minutes: float = 0.0         # public holiday hours paid at premium (outside overtime, s. 31)
    overtime_by_entry: dict = field(default_factory=dict)   # entry_id -> minutes
    overtime_exempt_reason: Optional[str] = None
    days: list = field(default_factory=list)                 # per ESA "day" (24-hour period)
    findings: list = field(default_factory=list)

    def as_dict(self) -> dict:
        r = lambda m: round(m / 60, 2)  # noqa: E731
        return {
            "user_id": self.user_id, "week_start": self.week_start, "week_end": self.week_end,
            "jurisdiction": self.jurisdiction, "ruleset_version": self.ruleset_version,
            "worked_hours": r(self.worked_minutes), "payable_hours": r(self.payable_minutes),
            "regular_hours": r(self.regular_minutes), "overtime_hours": r(self.overtime_minutes),
            "premium_hours": r(self.premium_minutes),
            "eating_minutes": round(self.eating_minutes), "paid_eating_minutes": round(self.paid_eating_minutes),
            "rest_break_minutes": round(self.rest_break_minutes),
            "overtime_by_entry": {str(k): round(v, 1) for k, v in self.overtime_by_entry.items()},
            "overtime_exempt_reason": self.overtime_exempt_reason,
            "days": self.days, "findings": [f.as_dict() for f in self.findings],
        }
