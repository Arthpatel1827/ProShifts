# Ontario rules implemented by the ProShifts Workforce Rules Engine

Rule set: `CA-ON`, version `2026-10-01` (built and checked on Dec 1, 2026).
Code: `backend/rules/jurisdictions/ontario.py` is the only place these numbers live.

The engine is a scheduling and record-keeping aid, not legal advice. Every finding names its
source so a person can check it. AI may explain a finding; it never decides one.

## Sources consulted (all official, read Dec 1, 2026)

| Source | Link |
| --- | --- |
| Employment Standards Act, 2000 (ESA), S.O. 2000, c. 41 | https://www.ontario.ca/laws/statute/00e41 |
| O. Reg. 285/01, When work deemed to be performed, exemptions and special rules | https://www.ontario.ca/laws/regulation/010285 |
| Your guide to the ESA: Hours of work | https://www.ontario.ca/document/your-guide-employment-standards-act-0/hours-work |
| Your guide to the ESA: Overtime pay | https://www.ontario.ca/document/your-guide-employment-standards-act-0/overtime-pay |
| Your guide to the ESA: Minimum wage (incl. three-hour rule) | https://www.ontario.ca/document/your-guide-employment-standards-act-0/minimum-wage |
| ESA Policy and Interpretation Manual, Part VII (hours of work, eating periods) | https://www.ontario.ca/document/employment-standard-act-policy-and-interpretation-manual/part-vii-hours-work-and-eating-periods |
| ESA Policy and Interpretation Manual, O. Reg. 285/01 | https://www.ontario.ca/document/employment-standard-act-policy-and-interpretation-manual/ontario-regulation-28501-when-work-deemed-be-performed-exemptions-and-special-rules |
| Industries and jobs with exemptions: managers and supervisors, IT professionals | https://www.ontario.ca/document/industries-and-jobs-exemptions-or-special-rules/government-employees-and-professionals |
| Ontario news release, minimum wage $17.95 from Oct 1, 2026 | https://news.ontario.ca/en/release/1007239/ontario-raising-minimum-wage-to-protect-workers-and-support-a-competitive-economy |
| Minimum age for work (OHSA, R.R.O. 1990, Reg. 851, s. 4) | https://www.ontario.ca/page/minimum-age-work |

## Rules

Severity: **exception** = worked time breaks the rule (needs review); **warning** = a schedule or a
week in progress is heading for it; **info** = a calculation (overtime hours, top-up pay), not a breach.

| Code | Rule | Source | Applies to | Calculation | Severity |
| --- | --- | --- | --- | --- | --- |
| `ON.OT.WEEKLY` | Overtime after 44 hours worked in a work week, at 1.5 times the regular rate; each overtime hour at the rate of the work done in that hour | ESA s. 22(1); guide "Overtime pay" | Everyone except a **confirmed** `manager_supervisor` or `it_professional` (O. Reg. 285/01 s. 8(b), 8(l)). The old "overtime eligible" switch no longer removes overtime: turned off without an exemption it is flagged (`ON.CLASS.REVIEW`) | Hours actually worked (eating periods excluded; rest breaks included, paid or not, O. Reg. 285/01 s. 1.1(1)(b)(ii)) per work week; hours above 44 are overtime, taken from the last hours worked | info |
| `ON.HOURS.DAILY` | No more than 8 hours in a day, or the established regular workday if longer, unless a written/electronic excess-hours agreement covers it | ESA s. 17(1)(a), 17(2), 17(5) | Not `manager_supervisor`, `it_professional` (O. Reg. 285/01 s. 4) | Hours worked in each "day" = 24-hour period starting with the first work after the previous day ended (Policy Manual, Part VII); limit = max(8, store regular workday, employee's agreed daily hours) | exception (worked) / warning (scheduled) |
| `ON.HOURS.WEEKLY` | No more than 48 hours in a work week unless agreed in writing/electronically | ESA s. 17(1)(b), 17(3) | as above | Hours worked per work week; limit = max(48, employee's agreed weekly hours) | exception / warning |
| `ON.REST.DAILY` | At least 11 consecutive hours free from work in each day; cannot be reduced by agreement | ESA s. 18(1); on-call exception s. 18(2) | as above | Longest stretch with no work inside each 24-hour "day" | exception |
| `ON.REST.BETWEEN` | At least 8 hours free between shifts, unless the two shifts total 13 hours or less, or there is a written/electronic agreement | ESA s. 18(3) | as above | Gap between consecutive time entries; skipped when combined hours worked ≤ 13 or the employee has the agreement flag | exception |
| `ON.REST.WEEKLY` | 24 consecutive hours free in each work week, or 48 consecutive hours in every two consecutive work weeks | ESA s. 18(4) | as above | Longest free stretch within the week; if under 24, the two-week window (this and the previous week) must have 48 | exception |
| `ON.EAT.PERIOD` | A 30-minute eating period so that no more than 5 consecutive hours are worked without one; may be split into two periods totalling 30 minutes by agreement | ESA s. 20(1), 20(2) | Everyone except `it_professional` (managers and supervisors keep eating periods) | Walk each time entry: an eating break of 30+ minutes (or, with the split agreement, eating breaks adding up to 30) resets the clock; a run over 5 hours is a finding | exception |
| `ON.PAY.MIN_WAGE` | At least the minimum wage: general $17.95 from Oct 1, 2026 ($17.60 Oct 1, 2025 – Sep 30, 2026); student $16.90 ($16.60) | ESA s. 23, s. 23.1; ontario.ca minimum wage guide | Students under 18 whose weekly hours do not exceed 28, or who work during a school holiday, may get the student rate (s. 23.1(1)) | Hourly rate against the rate in force on each worked day. The student rate counts only with a birth date showing the employee under 18 **on that day**; a student with no birth date is held to the general rate and flagged (`ON.PAY.STUDENT_AGE`). A student over 28 hours in a week gets a warning to confirm it was a school holiday (`ON.PAY.STUDENT_HOURS`) | exception |
| `ON.PAY.THREE_HOUR` | An employee who regularly works more than 3 hours a day, is required to report and works less than 3 hours, despite being available, gets at least 3 hours' pay at the regular rate | ESA s. 21.2; O. Reg. 285/01 s. 4.1 exemptions | Not applied when the employer could not provide work for reasons beyond its control (s. 21.2(2)): a manager confirms | Shifts under 3 worked hours for employees whose average worked day in the previous 28 days is over 3 hours; the top-up hours are reported for review, never added silently | info (review) |
| `ON.CLASS.REVIEW` | An exemption needs the duties test, not a title: supervisory or managerial work with other tasks only irregular or exceptional (O. Reg. 285/01 s. 4(1)(b), 8(b)); IT professional as defined in s. 1 (s. 4(3)(b), 8(l)) | O. Reg. 285/01 s. 1, 4, 8 | Employees marked exempt without a recorded confirmation; standard employees whose overtime switch is off | An exemption counts only when a manager confirms the duties and records what the person does (who and when are kept, and audited). Until then the employee is treated as standard and this warning shows | warning |
| `ON.AGE.MINIMUM` | Minimum working age: 14 in stores, offices, restaurant serving areas; 15 in factories incl. restaurant kitchens; 16 in logging | OHSA, R.R.O. 1990, Reg. 851, s. 4(1) | Employees with a birth date on file | Age on the shift's date against the store's workplace type | exception |

## Definitions used

- **Work week**: the employer may set a recurring seven-day period; otherwise Sunday to Saturday
  (ESA s. 1). ProShifts schedules run Monday to Sunday, so the store's labor policy sets the work
  week start, default Monday, editable.
- **Hours worked**: time from clock-in to clock-out, minus eating periods. Rest breaks count as
  work, paid or not, because a rest break other than an eating period is work while the employee
  must stay at the workplace (O. Reg. 285/01 s. 1.1(1)(b)(ii)). Breaks recorded before this
  feature have no type: 30 minutes or longer is treated as an eating period, shorter as a rest
  break.
- **Store time**: every day and week boundary is the store's own time zone, so a DST day is 23 or
  25 hours long.

## Pilot QA audit, Dec 2, 2026

Every rule above was re-checked against the ESA, O. Reg. 285/01 (e-Laws, in force from July 1,
2025, last amended by O. Reg. 477/24), the ESA guide and ontario.ca. Changes made, each with tests:

- Exemptions: a title no longer exempts anyone. `manager_supervisor` and `it_professional` count
  only once the duties test is confirmed and recorded (migration `f2a3b4c5d6e7`). Existing exempt
  rows start unconfirmed: full rules apply and `ON.CLASS.REVIEW` asks for a review.
- Overtime switch: the Team page's "overtime eligible" switch no longer turns Ontario overtime off.
- Student rate: requires a birth date and age under 18 on the day worked.
- Citation: minimum wage now cites ESA s. 23 and 23.1 (O. Reg. 285/01 s. 5 is room and board).
- Rest breaks: unpaid rest breaks were taken off hours worked. They now count as work
  (s. 1.1(1)(b)(ii)); only eating periods come off. If staff truly leave the premises on a short
  break, record it as an eating period or not at all.

Verified as already correct: s. 1.1 (paid rest breaks are work), s. 4(1)(b) covers ss. 17–19 only
(managers keep eating periods), s. 4(3)(b) (IT professionals: all of Part VII), s. 21.2 three-hour
rule, s. 22(1) 44 hours, s. 18(1)–(4), s. 20(1)–(2), rates $17.60/$16.60 and $17.95/$16.90, and
minimum ages 14 (serving areas, stores) / 15 (restaurant kitchens).

## Not implemented (known limits)

- Agreements under ESA s. 17 are only valid if the employee first got the Director's information
  document and acknowledged it (s. 17(5)). ProShifts records that an agreement exists, not that
  this step happened: the manager is responsible for the signed agreement.
- Interrupted eating periods: a 30-minute period cut short and resumed counts as two short breaks
  (flagged without a split agreement). The sweep's live reminders don't know about split agreements.
- Weekly rest: the 48-hour alternative is checked against this week plus the previous one only.
- Minimum age is per store (one workplace type). A restaurant with a kitchen should set
  "factory or kitchen" if any under-15 works there, or keep under-15s out of the kitchen.

- Overtime averaging agreements (ESA s. 22(2)–(3.1): written, up to 4 weeks, expiry within 2
  years, no Director approval since 2019), time off in lieu (s. 22(7): 1.5 h per overtime hour,
  within 3 or 12 months), public holiday pay (regular wages and vacation pay in the 4 work weeks
  before ÷ 20) and premium pay (1.5 times for hours worked on the holiday). Restaurants can require
  work on a public holiday that falls on a normal working day.
- Industry special thresholds and the seasonal hotel/restaurant rule (O. Reg. 285/01 s. 14:
  overtime after 50 hours for someone employed 24 weeks or less in a year and given room and
  board); room-and-board amounts counted as wages (s. 5); tips and tip pooling (ESA Part XIV.1).
- Exceptional circumstances (ESA s. 19) and on-call (s. 18(2)): a manager records them when
  resolving a finding.
- School-hours rules (Education Act) and whether a student's week was a school holiday.
- Other provinces: the architecture takes them (`rules/jurisdictions/`), none are written yet.
