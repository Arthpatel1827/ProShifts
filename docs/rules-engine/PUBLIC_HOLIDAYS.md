# Ontario public holiday pay (M7)

ProShifts calculates and explains Ontario public holiday pay (ESA Part X) for a pay period, including
holiday pay owed to an employee with no shift. It is a compliance-support tool, not legal advice.
Unclear cases go to the owner's Ontario payroll professional.

Sources, checked Dec 23, 2026:

- [Employment Standards Act, 2000](https://www.ontario.ca/laws/statute/00e41): s. 1 (definitions: public
  holiday, regular wages, premium pay), ss. 24–32, s. 11(5).
- [Your guide to the ESA: Public holidays](https://www.ontario.ca/document/your-guide-employment-standards-act-0/public-holidays).
- [Policy and Interpretation Manual, Part X](https://www.ontario.ca/document/employment-standard-act-policy-and-interpretation-manual/part-x-public-holidays).
- [Policy and Interpretation Manual, Part I](https://ontario.ca/document/employment-standard-act-policy-and-interpretation-manual/part-i-definitions):
  Canada Day is July 2 when July 1 is a Sunday; an overnight shift belongs to the day it began.

## Where the code is

| Layer | File | What |
| --- | --- | --- |
| Calendar, windows, money, decision (pure) | `backend/rules/holidays.py` | `ontario_holidays`, `lookback_window`, `public_holiday_pay`, `premium_pay`, `decide` |
| Facts, evidence, lookback, workflow | `backend/services/holiday_service.py` | `evidence`, `lookback`, `evaluate`, `period_items`, `freeze`, earnings records |
| Overtime exclusion (s. 31) | `backend/rules/engine.py`, `services/compliance_service.py` | entries paid at premium are not counted toward 44 h |
| Timesheet, approval, close, CSV | `backend/services/pay_period_service.py` | money per row, holiday items, blockers, freeze, export columns |
| API | `backend/routes/compliance.py` | `/compliance/holidays…`, `/compliance/holiday-earnings…` |
| Manager review | `frontend/myschedule-web/components/manager/compliance/holiday-review.tsx` | in Pay periods |

## The calculation

1. **Calendar.** Nine holidays a year. Only Canada Day moves (to July 2 when July 1 is a Sunday). A
   holiday on a weekend does not move: whether it is ordinarily a working day is decided per employee.
2. **Which day.** A shift belongs to the store-local day it started on (Ministry policy). Elapsed time,
   overtime weeks and hour limits are unchanged.
3. **Facts a person establishes.** These are recorded with who and when:
    - whether the holiday is ordinarily a working day;
    - whether the employee is on vacation;
    - whether work was required (s. 28: restaurants), agreed (s. 27 / s. 30) or neither;
    - the dates and references of agreements;
    - the employer's selection under s. 28;
    - the last-and-first result and reasonable cause;
    - leave or lay-off, exemption, room and board.

    A schedule only *suggests* an ordinary working day; it never decides one.
4. **Last and first.** When punches show both adjacent regularly scheduled days fully worked, the rule is
   met automatically. Otherwise a reviewer decides, with a note. A missing punch, a future shift or an
   alert never denies pay.
5. **Paths** (`rules/holidays.PATHS`):

    | Situation | Path | Owed |
    | --- | --- | --- |
    | Ordinary working day off | S26_DAY_OFF | Public holiday pay |
    | Non-working day or vacation | S29_SUBSTITUTE / S29_PAY_INSTEAD | Substitute day with public holiday pay, or holiday pay with an agreement |
    | On leave or lay-off | S29_LEAVE_LAYOFF | Public holiday pay |
    | Required (s. 28) | S28_PREMIUM / S28_SUBSTITUTE | Employer's selection |
    | Agreed (s. 27 / s. 30) | S27_/S30_PREMIUM (agreement) or S27_/S30_SUBSTITUTE (default) | |
    | Failed without reasonable cause, worked part | PREMIUM_ONLY | 1.5× for hours actually worked |
    | Failed last-and-first, no work | NOT_QUALIFIED | Nothing |
    | Agreed or required shift not worked, no cause | NO_WORK_NO_CAUSE | Nothing |
    | Exemption recorded with a basis | EXEMPT | Nothing |

6. **Amount.**
    - Formula: (regular wages earned + vacation pay payable in the four complete work weeks before the
      week containing the day) ÷ 20, rounded to the cent. A substitute day anchors the window to the
      substitute day. A payout at termination (s. 32) anchors it to the actual holiday.
    - Regular wages exclude overtime pay, premium pay and public holiday pay. Paid eating periods and
      punch rounding are paid at the regular rate.
    - Days are counted from approved timesheet snapshots first (frozen rates). Next come live entries,
      which are marked *preview*. Days before the store's `holiday_history_start` need a verified
      earnings record. Days before the hire date count as a verified zero.
    - Vacation pay follows the employee's recorded method: a percentage paid each pay (also owed on
      holiday pay paid in the window), or paid when taken (needs a verified record). If no method is
      recorded, the amount goes to review. 4% is never assumed.
7. **Premium.** 1.5 × the regular rate for each hour worked on the holiday. This includes the base wage
   once, and the hours are excluded from overtime (s. 31). Substitute-path holiday hours are paid at the
   regular rate and do count toward overtime.

## Workflow

- **Review.** Pay periods → "Public holidays: decide before the day" lists the last and next 45 days.
  "Public holidays in this period" explains every amount: dates, decision, window, wages, vacation pay,
  hours, formula and substitute status. Review opens the facts form, the evidence, the substitute day
  and its printable statement, the payroll-provider override and the verified earnings records.
- **Who can do what.**
    - Supervisor and above at the employee's pay store: view.
    - Owner, GM and manager: decide, set substitutes, record a payroll-provider amount.
    - Owner and GM only: record or void verified earnings.
    - Other stores and companies: refused (403/404).
- **Approval.** Approval is refused while any holiday item for that timesheet is `needs_review`,
  `preview` (earnings at another store not yet approved) or `upcoming`. On approval, each payable part
  is frozen once to the period, with its row locked: decision, facts, evidence, window, formula,
  fingerprint and rule version. A part already frozen elsewhere is never paid again. Unapproving
  releases it.
- **Closing.** Closing requires approval of everyone owed holiday pay here, including people with no
  shift.
- **Corrections.** A correction to inputs in a lookback window after approval shows *inputs changed
  after approval*. The approved amount stays frozen, and the adjustment goes through the existing
  reopen process.
- **Substitutes.** Each substitute records:
    - the date (deadline: 3 months, or 12 with an agreement made before the holiday);
    - the date the written statement was actually given (printing records nothing; late or missing is
      flagged, pay is never erased);
    - payment in the period containing the substitute day.

  A properly scheduled future substitute does not block the original period. Employment ending first
  is flagged for final pay (ss. 32, 11(5)).

## Payroll CSV schema change

Seven columns were added after `scheduled_hours`. Existing columns keep their names and order.

| Column | Meaning |
| --- | --- |
| `premium_hours` | Hours worked on a holiday paid at 1.5× (not in `regular_hours` or `overtime_hours`) |
| `regular_pay` | Regular-rate pay (regular hours, paid eating periods, rounding) |
| `overtime_pay` | Overtime hours × 1.5 × rate |
| `premium_pay` | Premium hours × 1.5 × rate (includes their base wage once) |
| `holiday_pay` | Public holiday pay paid in this period (holiday, substitute day or termination payout) |
| `total_pay` | regular + overtime + premium + holiday (before deductions and any separate vacation pay) |
| `holiday_detail` | Per holiday: date, path, window, formula → amount; payroll-provider reference if used |

`regular_hours` now excludes premium hours. Exports of periods approved before M7 have blank new columns.

Importer notes (M7.1):

- `total_pay` already includes premium pay, and premium pay includes the base wage for premium hours.
  Never add base pay for `worked_hours` on top: pay `regular_pay + overtime_pay + premium_pay + holiday_pay`.
- A blank money column means the period was approved before M7: treat it as "not provided", not zero.
- A payroll-provider amount appears in `holiday_detail` as `PROVIDER <reference>` and in `holiday_pay`, once.

## Migration and rollback

- Migration `g3b4c5d6e7f8` (revises `f2a3b4c5d6e7`):
    - adds the `holiday_entitlement` and `holiday_earnings_record` tables;
    - adds `employment.vacation_pay_method` and `employment.vacation_pay_percent`;
    - adds `labor_policy.holiday_history_start`.
- It only adds; no existing row changes.
- Rollback: `flask --app app.py db downgrade f2a3b4c5d6e7`. This drops the two tables, including any
  holiday decisions recorded in them, and the three columns.
- Back up first. Approved timesheet snapshots that include holiday items stay in `timesheet_approval`.

## M7.1 corrections (independent review, Dec 28, 2026)

Regression tests: `backend/tests/test_m71_review.py` (R1–R8) and `test_m71_concurrency.py` (independent
PostgreSQL sessions). The corrections:

- **R1 provider amounts.** A provider amount is public holiday pay for the holiday, paid once on its pay
  date (default: the holiday) at the pay store. Hours worked that day need a stated treatment
  (premium or regular). It is frozen, exported and locked like any other decision.
- **R2 qualification.** The last-and-first rule applies to s. 29 too (s. 29(4)): non-working days,
  vacation, pay-instead agreements, and leave or lay-off (about the leave). Approved time off removes a day
  from the schedule (guide: Lev, George): the rule moves to the scheduled day before or after it. Only
  a fully worked shift counts automatically; any shortfall goes to the reviewer and is never denied
  automatically. Nothing is confirmed before it happens, and an exceptional decision needs a note.
  Booleans are strict.
- **R3 substitute statements.** The planned arrangement (`rules.holidays.plan`) shows the substitute
  terms before attendance is known, so the statement can be given before the holiday. A new date
  clears the recorded delivery; earlier statements are kept in the history. Hours recorded on the
  substitute day are flagged, and a past date alone doesn't mean the day was taken. A later
  substitute is reviewed in the period that pays it; it doesn't block the original period.
- **R4 biweekly payroll.** The timesheet's own days count as "approved together" both in the view and in
  the approval, so the two agree. That includes holiday pay inside the same approval. The server
  returns `can_approve` and `approval_blockers`. Days from other unapproved timesheets still block.
- **R5 vacation pay.** No two active earnings records may overlap, whatever their kind. Percentages
  apply only to days without a record. No entitlement is created for holidays before hire or before
  ProShifts' records. At five years of employment, a rate below 6% is flagged (ESA s. 35.2, PIM Part XI).
- **R6 history and rounding.** Approved snapshots are never repriced at today's rate. Pre-M7 rows (no
  money fields), null rows and entries added after approval go to review. Rounding adjusts the
  entry's own kind of time and never makes an amount negative (to be confirmed with payroll).
  Timesheets show `approved_totals` apart from the recalculation.
- **R7 immutable approvals.** Approval records the basis of every holiday decision it used, whether pay
  is due now or later and whichever store. The decision stays locked until that approval is removed. A
  correction that withdraws an approval releases it. Closing revalidates holiday pay against the
  approval. Approve, unapprove and close lock the period row. `freeze()` re-reads the holiday rows
  `FOR UPDATE` and refuses (409) a decision that changed after the sheet was built.
  `ensure()` inserts in its own transaction (`ON CONFLICT DO NOTHING`), so it never commits the
  caller's transaction or releases its locks.
- **R8 coverage and scope.** General Managers are evaluated even with no shifts; owners only when
  they worked the holiday. A multi-store employee needs an effective-dated primary payroll store
  (`payroll_store_assignment`, `/compliance/payroll-stores`). Earnings records are visible only to
  managers and above at the employee's pay store. Non-Ontario stores list no holidays. An employee's
  own timesheet shows only holiday names, dates, labels and amounts. Unassigned punches, mixed work
  weeks and other-jurisdiction hours in the lookback are flagged.

Migration `h4c5d6e7f8a9` (revises `g3b4c5d6e7f8`) adds `payroll_store_assignment` and
`holiday_entitlement.external_pay_date` / `external_hours_treatment`. Rollback:
`flask --app app.py db downgrade g3b4c5d6e7f8`.

## M7.1 follow-up corrections (second review, Dec 28, 2026)

Regression tests: `backend/tests/test_m71_followup.py`.

- **R9 premium rounding.** A premium entry is paid on max(actual, payable) minutes, never fewer than
  actually worked. Timesheet rows show `actual_minutes`, `payable_minutes` and `premium_minutes`.
- **R10 backdated payroll store.** A primary-payroll-store change dated before a punch with no shift
  that is already in an approved timesheet (any store) is refused. A punch approved at one store is
  never listed at another.
- **R11 settled periods.** A payment whose natural pay period is closed, or already approved for that
  employee without it, is carried forward to the next open period. It is marked `carried_from` and
  "carried from …" in the CSV, and is never dropped or added to an approved snapshot. A change aimed at
  a closed period needs an owner or GM. Closing creates every covered person's holiday rows, then
  revalidates all money and hours against each approval and rechecks blockers that appeared since.
- **R12 roles vs employment.** Everyone with an employment record is covered, whatever their app role.
  Someone recorded only as an owner gets the question "employee of this business?"
  (`is_employee`); no means `NOT_AN_EMPLOYEE`, and unknown means review.
- **R13 statements.** A recorded delivery stores the statement exactly as given (version, SHA-256,
  substitute date, delivery date). `GET …/statement?version=N` returns it unchanged. Anything not
  delivered is returned as a marked DRAFT.
- **Product decisions (Dec 28).** Previews during a period; final approval only after the period's
  last day in store time. The demo tool's start dates now precede its generated punches.

## Known limits

- Overtime averaging and time off in lieu interact with holidays; neither is supported.
- Room and board, the s. 14 seasonal rule and tips are routed to the payroll provider.
- Employer scope is one ProShifts company. Related employers (s. 4) aren't combined.
- Different work-week start days across stores of one employer are flagged for review, not resolved.
- Agreement validity is recorded as a date and a reference only.
- Eligibility is decided once, at the original holiday; the substitute day isn't tested again (s. 29(4)).
- Partial-day schedule changes are taken from the edited shift; approved time off is whole days only.
- The weekday-pattern suggestion is a hint, not a decision.
