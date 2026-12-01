# rules/jurisdictions/__init__.py
"""Registry of rule sets by jurisdiction code. To add a province: write its module with
VERSIONS and register it below. Nothing else in the app changes."""
from datetime import date

from rules.jurisdictions import ontario

_REGISTRY = {"CA-ON": ontario.VERSIONS}


def available() -> list:
    return [{"code": code, "name": versions[-1].name, "versions": [v.version for v in versions]}
            for code, versions in _REGISTRY.items()]


def get_ruleset(code: str, on: date):
    """The version in force on `on` (the earliest one for dates before every version)."""
    versions = _REGISTRY.get(code)
    if not versions:
        raise ValueError(f"No labor rules for jurisdiction {code!r}")
    current = versions[0]
    for v in versions:
        if v.effective_from <= on:
            current = v
    return current
