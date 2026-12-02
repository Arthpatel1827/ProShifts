# rules/jurisdictions/base.py
"""What a jurisdiction's rule set holds. Each province is one module filling this in; the engine
reads only these fields, so adding a province never touches the engine or the app."""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Mapping, NamedTuple, Optional


class Source(NamedTuple):
    citation: str
    url: str


@dataclass(frozen=True)
class RuleSet:
    code: str                              # e.g. CA-ON
    name: str
    version: str                           # effective date of this version, YYYY-MM-DD
    effective_from: date
    overtime_threshold_hours: float
    overtime_multiplier: Decimal
    daily_limit_hours: float
    weekly_limit_hours: float
    daily_rest_hours: float
    between_shifts_hours: float
    between_shifts_exempt_total_hours: float
    weekly_rest_hours: float
    biweekly_rest_hours: float
    eating_after_hours: float
    eating_minutes: float
    three_hour_minimum: float
    general_min_wage: Decimal
    student_min_wage: Decimal
    student_max_weekly_hours: float
    min_age: Mapping[str, int]
    exemptions: Mapping[str, frozenset]    # classification -> rule codes that do not apply
    sources: Mapping[str, Source]
    default_week_start_day: int = 6
    notes: Optional[str] = None

    def applies(self, code: str, classification: str) -> bool:
        return code not in self.exemptions.get(classification, frozenset())

    def source(self, code: str) -> Source:
        return self.sources.get(code, Source(code, ""))
