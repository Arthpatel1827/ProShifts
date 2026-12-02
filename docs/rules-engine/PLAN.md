# ProShifts Workforce Rules Engine: technical plan

Branch: `integration/proshifts-consolidated`. Written Dec 1, 2026 after an audit of the code.
Rules and sources: `ONTARIO_RULES.md`.

## What exists and is reused

| Area | Existing code | Reused for |
| --- | --- | --- |
| Clock-in/out | `services/time_entry_service.py` (GPS, daily PIN, kiosk, ±15 min windows, row locks) | Attendance policy replaces the fixed ±15 min with store settings (default stays 15) |
| Breaks | `BreakEntry` (actual), `ShiftBreak` (planned), `break_suggestion_service.py` | Break kinds (eating / rest), paid flag, missed and short eating periods |
| Corrections | `TimeEntryAudit` + `correct_entry` / `add_break` … | Original punches stay in the audit trail; auto punch-out and rounding write audit rows too |
| Hours and cost | `employee_hours_service.py`, `ShiftService.get_labor_cost` | Overtime hours and cost come from the engine instead of a scheduled-hours estimate |
| Roles | `utils/roles.py` levels, `ShiftService._assert_manager` | Supervisors and up view; Managers and up (APPROVER_ROLES) change policies, approve, close |
| Stores and time | `Location.timezone`, `utils/timezones.py` | Every day and week boundary in store time |
| Jobs | Celery beat (`workers/tasks.py`, every minute) | Attendance sweep, auto punch-out, notifications (one task, idempotent) |
| Notifications | `NotificationService.create` + sockets | All alerts; duplicates prevented by a dedupe key |

## What is built (milestones)

1. **Core engine (M2)** – `backend/rules/`: `types.py` (pure data), `engine.py` (deterministic
   evaluator), `jurisdictions/ontario.py` (versioned rule set), `jurisdictions/__init__.py`
   (registry by code and date). No database access inside the engine: callers pass facts in, so
   every result can be reproduced and tested.
   - DB: `labor_policy` (one row per store: jurisdiction, work-week start, regular workday,
     workplace type, attendance and break settings) + `labor_policy_audit`;
     `employment.labor_classification`, agreement fields, `app_user.birth_date`;
     `break_entry.kind`, `break_entry.paid`.
   - API: `GET /compliance/rules`, `GET/PUT /compliance/policy`, `GET /compliance/evaluate`,
     `PUT /compliance/classification/<emp_id>`.
2. **Attendance and breaks (M3)** – `attendance_exception` table (dedupe key, status, audit of
   who resolved it); payable vs. original punch times (rounding stored separately, never over
   the original); auto punch-out marked `system` with an audit row and a manager alert.
3. **Pay periods (M4)** – `pay_period` (weekly / biweekly per store, open → closed → reopened),
   `timesheet_approval` (per employee per period, with a frozen snapshot of the engine result and
   rule-set version), CSV export.
4. **Screens (M5)** – web: Compliance dashboard, Labor policy settings, classifications on the
   employee profile, Pay periods; phone: My attendance and timesheet, manager exceptions list.
5. **Regression (M6)**.

## Tests

`tests/test_rules_engine.py` (pure engine: overtime, limits, rest, eating, DST, overnight,
classifications, minimum wage, three-hour rule, minimum age), `tests/test_compliance_api.py`
(policy, classification, evaluate, tenant isolation, permissions), later milestones add their own.
