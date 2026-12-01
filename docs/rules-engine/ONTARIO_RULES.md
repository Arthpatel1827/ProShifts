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
| `ON.OT.WEEKLY` | Overtime after 44 hours worked in a work week, at 1.5 times the regular rate; each overtime hour at the rate of the work done in that hour | ESA s. 22(1); guide "Overtime pay" | Everyone except `manager_supervisor` and `it_professional` (O. Reg. 285/01 s. 8) and employees marked not overtime-eligible | Hours actually worked (eating periods excluded, paid rest breaks at the workplace included, O. Reg. 285/01 s. 1.1) per work week; hours above 44 are overtime, taken from the last hours worked | info |
| `ON.HOURS.DAILY` | No more than 8 hours in a day, or the established regular workday if longer, unless a written/electronic excess-hours agreement covers it | ESA s. 17(1)(a), 17(2), 17(5) | Not `manager_supervisor`, `it_professional` (O. Reg. 285/01 s. 4) | Hours worked in each "day" = 24-hour period starting with the first work after the previous day ended (Policy Manual, Part VII); limit = max(8, store regular workday, employee's agreed daily hours) | exception (worked) / warning (scheduled) |
| `ON.HOURS.WEEKLY` | No more than 48 hours in a work week unless agreed in writing/electronically | ESA s. 17(1)(b), 17(3) | as above | Hours worked per work week; limit = max(48, employee's agreed weekly hours) | exception / warning |
| `ON.REST.DAILY` | At least 11 consecutive hours free from work in each day; cannot be reduced by agreement | ESA s. 18(1); on-call exception s. 18(2) | as above | Longest stretch with no work inside each 24-hour "day" | exception |
| `ON.REST.BETWEEN` | At least 8 hours free between shifts, unless the two shifts total 13 hours or less, or there is a written/electronic agreement | ESA s. 18(3) | as above | Gap between consecutive time entries; skipped when combined hours worked ≤ 13 or the employee has the agreement flag | exception |
| `ON.REST.WEEKLY` | 24 consecutive hours free in each work week, or 48 consecutive hours in every two consecutive work weeks | ESA s. 18(4) | as above | Longest free stretch within the week; if under 24, the two-week window (this and the previous week) must have 48 | exception |
| `ON.EAT.PERIOD` | A 30-minute eating period so that no more than 5 consecutive hours are worked without one; may be split into two periods totalling 30 minutes by agreement | ESA s. 20(1), 20(2) | Everyone except `it_professional` (managers and supervisors keep eating periods) | Walk each time entry: an eating break of 30+ minutes (or, with the split agreement, eating breaks adding up to 30) resets the clock; a run over 5 hours is a finding | exception |
| `ON.PAY.MIN_WAGE` | At least the minimum wage: general $17.95 from Oct 1, 2026 ($17.60 Oct 1, 2025 – Sep 30, 2026); student $16.90 ($16.60) | ESA s. 23; O. Reg. 285/01 s. 5; ontario.ca minimum wage page | Students under 18 working no more than 28 hours a week in a school week, or during school holidays, may get the student rate | Hourly rate against the rate in force on each worked day; a student over 28 hours in a week gets a warning to confirm it was a school holiday | exception |
| `ON.PAY.THREE_HOUR` | An employee who regularly works more than 3 hours a day, is required to report and works less than 3 hours, despite being available, gets at least 3 hours' pay at the regular rate | ESA s. 21.2; O. Reg. 285/01 s. 4.1 exemptions | Not applied when the employer could not provide work for reasons beyond its control (s. 21.2(2)): a manager confirms | Shifts under 3 worked hours for employees whose average worked day in the previous 28 days is over 3 hours; the top-up hours are reported for review, never added silently | info (review) |
| `ON.AGE.MINIMUM` | Minimum working age: 14 in stores, offices, restaurant serving areas; 15 in factories incl. restaurant kitchens; 16 in logging | OHSA, R.R.O. 1990, Reg. 851, s. 4(1) | Employees with a birth date on file | Age on the shift's date against the store's workplace type | exception |

## Definitions used

- **Work week**: the employer may set a recurring seven-day period; otherwise Sunday to Saturday
  (ESA s. 1). ProShifts schedules run Monday to Sunday, so the store's labor policy sets the work
  week start, default Monday, editable.
- **Hours worked**: time from clock-in to clock-out, minus eating periods. Paid rest breaks at the
  workplace count as work (O. Reg. 285/01 s. 1.1(1)(b)(ii)). Breaks recorded before this feature
  have no type: 30 minutes or longer is treated as an eating period, shorter as a rest break.
- **Store time**: every day and week boundary is the store's own time zone, so a DST day is 23 or
  25 hours long.

## Not implemented (known limits)

- Overtime averaging agreements (ESA s. 22(2)), time off in lieu, public holiday pay and premium
  pay. Flagged as limitations, not silently ignored.
- Industry special thresholds (e.g. 50 or 55 hours for listed industries, O. Reg. 285/01) and
  the seasonal hotel/restaurant rule with room and board (O. Reg. 285/01 s. 14).
- Exceptional circumstances (ESA s. 19) and on-call (s. 18(2)): a manager records them when
  resolving a finding.
- School-hours rules (Education Act) and whether a student's week was a school holiday.
- Other provinces: the architecture takes them (`rules/jurisdictions/`), none are written yet.
