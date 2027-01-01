// Workforce Rules Engine (backend /compliance): labor policy, classifications, attendance
// exceptions, the manager dashboard and pay periods.
import { api, qs } from "./client";

export type Severity = "exception" | "warning" | "info";

export type AttendanceSettings = {
    early_clock_in_minutes: number;
    late_clock_in_minutes: number;
    early_clock_out_minutes: number;
    late_clock_out_minutes: number;
    late_grace_minutes: number;
    missed_clock_in_minutes: number;
    auto_punch_out_minutes: number | null;
    rounding_minutes: number;
    break_reminder_minutes: number;
};

export type LaborPolicy = {
    location_id: number;
    configured: boolean;
    jurisdiction: string;
    week_start_day: number;
    regular_workday_hours: number | null;
    workplace_type: "other" | "factory" | "logging";
    timezone: string;
    attendance: AttendanceSettings;
    rounding_note: string | null;
    pay_frequency: "weekly" | "biweekly";
    pay_period_anchor: string | null;
    /** From this date ProShifts holds complete time and pay records (public holiday lookback). */
    holiday_history_start: string | null;
};

export type Classification = {
    emp_id: number;
    user_id: number;
    labor_classification: "standard" | "manager_supervisor" | "it_professional";
    is_student: boolean;
    overtime_eligible: boolean;
    daily_hours_agreement: number | null;
    weekly_hours_agreement: number | null;
    split_eating_agreement: boolean;
    short_rest_agreement: boolean;
    birth_date: string | null;
    /** Exempt classifications count only once someone confirms the duties test. */
    classification_confirmed: boolean;
    classification_basis: string | null;
    classification_confirmed_by: number | null;
    classification_confirmed_at: string | null;
    /** The legal test for the current classification (null for standard). */
    duties_test: string | null;
    /** Shown instead of the birth date to supervisors. */
    is_minor: boolean | null;
    /** How vacation pay is paid (public holiday pay lookback); null = not recorded yet. */
    vacation_pay_method?: "each_pay" | "when_taken" | null;
    vacation_pay_percent?: number | null;
    duties_confirmed?: boolean;
    duties_basis?: string;
};

export type AttendanceException = {
    exception_id: number;
    location_id: number;
    user_id: number;
    entry_id: number | null;
    name: string;
    kind: string;
    title: string;
    severity: Severity;
    occurred_on: string;
    minutes: number | null;
    description: string;
    status: "open" | "acknowledged" | "resolved" | "dismissed";
    resolution_note: string | null;
    history: { by: number; at: string; from: string; to: string; note: string | null }[];
};

export type WorkingRow = { user_id: number; name: string; entry_id: number; since: string; on_break: boolean; minutes_since_eating: number; eating_due_at: string; shift_end: string | null; minutes_past_shift_end: number | null };
export type ExpectedRow = { user_id: number; name: string; shift_id: number; start: string; end: string; minutes_late?: number };
export type HoursRow = {
    user_id: number; name: string; worked_hours: number; overtime_hours: number; projected_hours: number | null;
    exempt: string | null; status: "ok" | "approaching" | "overtime"; overtime_cost: string | null;
    overtime_premium: string | null; exceptions: number; week_start: string;
};

export type PeriodSummary = {
    timesheets: number; approved: number; awaiting_approval: number; with_exceptions: number;
    incomplete: number; worked_hours: number; overtime_hours: number; holiday_review?: number;
};

export type PayPeriod = {
    period_id: number; location_id: number; start_date: string; end_date: string; status: "open" | "closed";
    current: boolean; ended: boolean; approved_count: number; closed_at: string | null;
    history: { action: string; by?: number; at: string; reason?: string }[];
};

export type ComplianceDashboard = {
    date: string;
    timezone: string;
    attendance: { working: WorkingRow[]; expected: ExpectedRow[]; not_clocked_in: ExpectedRow[]; late_today: AttendanceException[]; missed_clock_out: AttendanceException[] };
    breaks: { approaching: WorkingRow[]; overdue: WorkingRow[]; missed_today: AttendanceException[] };
    hours: HoursRow[];
    overtime_cost_total: string;
    open_exceptions: Record<string, number>;
    open_exception_total: number;
    periods: (PayPeriod & { summary: PeriodSummary })[];
    disclaimer: string;
};

export type Finding = { code: string; severity: Severity; title: string; detail: string; date: string; source: string; source_url: string };

export type Timesheet = {
    period_id: number; user_id: number; emp_id: number | null; name: string; email: string;
    hourly_rate: string | null; scheduled_hours: number; worked_hours: number; regular_hours: number;
    overtime_hours: number; payable_hours: number; paid_eating_minutes: number; unpaid_eating_minutes: number;
    rest_break_minutes: number; missing_punches: { entry_id: number; clock_in: string }[];
    manager_corrections: number; system_adjustments: number; open_exceptions: number;
    compliance_findings: Finding[]; unresolved_compliance: number; approved: boolean; approved_at: string | null;
    entries: { entry_id: number; date: string; clock_in: string; clock_out: string; worked_hours: number; overtime_hours: number;
               auto_punched_out: boolean; corrected: boolean; premium_hours?: number; holiday?: string | null;
               regular_wages?: string | null; overtime_pay?: string | null; premium_pay?: string | null; actual_minutes?: number; payable_minutes?: number; premium_minutes?: number }[];
    premium_hours?: number;
    regular_pay?: string | null; overtime_pay?: string | null; premium_pay?: string | null;
    holiday_pay?: string; total_pay?: string | null;
    holidays?: HolidayItem[]; holiday_blockers?: string[];
    /** The server's single answer for the Approve button (M7.1, review R4). */
    can_approve?: boolean; approval_blockers?: string[];
    /** What was approved, shown apart from today's recalculation (review R6). */
    approved_totals?: { regular_pay: string | null; overtime_pay: string | null; premium_pay: string | null;
                        holiday_pay: string | null; total_pay: string | null } | null;
    changed_since_approval?: boolean;
};

// ── Public holidays (ESA Part X) ────────────────────────────────────────────────
export type HolidayStatus = "ready" | "needs_review" | "preview" | "not_owed" | "resolved_external" | "upcoming";

export type Lookback = {
    window_start: string; window_end: string; status: "final" | "preview" | "incomplete" | "future";
    regular_wages: string | null; vacation_pay: string | null; amount: string | null; formula: string | null;
    issues: string[]; flags?: string[]; preview_days: string[]; verified_zero_days?: number; note?: string;
    sources: { kind: string; reference?: string; dates?: string; date?: string; regular_wages?: string | null; vacation_pay?: string | null }[];
};

export type HolidayFacts = {
    is_employee?: boolean | null;
    ordinary_working_day?: boolean | null; on_vacation?: boolean | null; leave_or_layoff?: boolean;
    part_x_exempt?: boolean; exemption_basis?: string; room_and_board?: boolean;
    work_arrangement?: "none" | "required" | "agreed" | null;
    work_agreement_date?: string | null; work_agreement_ref?: string;
    compensation?: "premium" | "substitute" | null;
    premium_agreement_date?: string | null; premium_agreement_ref?: string;
    pay_instead_agreement_date?: string | null; pay_instead_agreement_ref?: string;
    qualification?: "met" | "reasonable_cause" | "failed" | null;
    holiday_work?: "completed" | "reasonable_cause" | "no_reasonable_cause" | null;
    note?: string;
};

export type HolidayEntitlement = {
    ent_id: number; user_id: number; name: string; pay_location_id: number;
    holiday_date: string; holiday_name: string; status: HolidayStatus;
    facts: HolidayFacts;
    evidence: {
        worked_minutes_on_holiday: number; scheduled_minutes_on_holiday: number; open_entries_on_holiday: number[];
        unassigned_entries_on_holiday?: number[]; employee_status_unknown?: boolean;
        last_first: "met" | "pending" | "unclear" | "unassigned" | "none"; same_weekday_last_4_weeks: number;
        suggested_ordinary_working_day: boolean;
        last_first_detail: { last_before?: string | null; last_before_result?: string; last_before_note?: string;
                             first_after?: string | null; first_after_result?: string; first_after_note?: string;
                             approved_days_off_skipped?: string[] };
    };
    decision: { status: string; path: string | null; label: string; legal_basis: string; holiday_pay: boolean;
                substitute: boolean; premium_hours: boolean; regular_hours: boolean; missing: string[]; notes: string[] };
    decided_by: number | null; decided_at: string | null;
    planned?: HolidayEntitlement["decision"];
    pay_location_name?: string; pay_store_confirmed?: boolean; locked?: boolean;
    decision_actions?: string[];
    holiday_component: { kind: "holiday_pay" | "provider"; pay_date: string; lookback: Lookback | null; holiday_pay: string | null;
                         status: string; reference?: string; formula?: string; actions?: string[] } | null;
    substitute_component: {
        kind: string; substitute_date: string | null; deadline: string; statement_given_on: string | null;
        extension_agreement_date: string | null; status_label?: string; pay_date?: string | null; holiday_pay?: string | null;
        status?: string; lookback?: Lookback; termination?: boolean; planned?: boolean; note?: string;
        statements?: { version: number | null; substitute_date: string | null; given_on: string | null; by: number;
                       recorded_at: string; superseded: boolean; sha256: string | null }[];
    } | null;
    external: { amount: string; reference: string; pay_date: string; hours_treatment: "premium" | "regular" | null;
                by: number; at: string } | null;
    premium_note?: string; regular_note?: string;
    actions: string[]; flags: string[];
    frozen: Record<string, { period_id: number; holiday_pay: string | null; frozen_at: string }> | null;
    holiday_period_id: number | null; substitute_period_id: number | null;
    history: { action: string; by?: number; at: string; [k: string]: unknown }[];
};

export type HolidayItem = HolidayEntitlement & {
    payable: { part: "holiday" | "substitute"; pay_date: string | null; holiday_pay: string | null; status: string;
               window_start: string | null; window_end: string | null; formula: string | null; already_paid_in_period: number | null;
               provider_reference?: string | null; carried_from?: string | null;
               due_date?: string | null; overdue?: boolean }[];
    pays_here: boolean; worked_here: boolean; blockers?: string[];
};

export type EarningsRecord = {
    record_id: number; user_id: number; kind: "earnings" | "vacation_pay"; start_date: string; end_date: string;
    regular_wages: string | null; vacation_pay: string; external_reference: string; note: string | null;
    recorded_by: number; recorded_at: string; voided_at: string | null; void_reason: string | null;
};

export async function listHolidays(locationId: number, start?: string, end?: string) {
    return api.get<{ holidays: { holiday_date: string; holiday_name: string; employees: HolidayEntitlement[];
                                 summary: Record<HolidayStatus, number> }[];
                     outstanding_substitutes: HolidayEntitlement[]; can_decide: boolean; can_record_earnings: boolean }>(
        `/compliance/holidays${qs({ location_id: locationId, start, end })}`);
}

/** Every holiday obligation of this pay store not yet confirmed paid or decided not owed (review
 *  Jan 1, P01-P04). Each line has a stable obligation id and a lifecycle; dates are kept apart:
 *  the first recorded pay date, the current target, the deadline and whether it was carried. */
export type ObligationLifecycle =
    | "needs_decision" | "unscheduled" | "planned" | "scheduled" | "owed" | "approved"
    | "closed_not_exported" | "exported" | "adjustment_needed" | "settled";
export type OutstandingHoliday = {
    ent_id: number; user_id: number; name: string; holiday_name: string; holiday_date: string;
    employment_ended: string | null; part: "holiday" | "substitute" | "decision"; obligation_id: string;
    lifecycle: ObligationLifecycle; status: string; amount: string | null;
    due_date: string | null; original_pay_date: string | null; deadline: string | null;
    days_outstanding: number | null; overdue: boolean; due_now: boolean; carried: boolean;
    carried_from?: string | null; export_version?: number | null;
    settlement?: { reference: string | null; note: string | null; settled_on: string; export_version: number; amount: string | null } | null;
    pays_in_period: { start_date: string; end_date: string } | null; actions: string[];
};
export type OutstandingInventory = {
    checked_from?: string; checked_to?: string; basis: string; employee_holidays_checked?: number;
    complete: boolean; missing?: { user_id: number; holiday_date: string }[];
};

export async function listOutstandingHolidays(locationId: number, includeSettled = false) {
    return api.get<{ as_of: string; outstanding: OutstandingHoliday[]; total_owed: string; total_due_now: string;
                     inventory: OutstandingInventory }>(
        `/compliance/holidays/outstanding${qs({ location_id: locationId, include: includeSettled ? "settled" : undefined })}`);
}

/** Confirm an exported holiday payment was actually paid (owners and GMs). */
export async function settleHoliday(entId: number, body: { part: "holiday" | "substitute"; reference?: string; note?: string; settled_on: string }) {
    return api.post<HolidayEntitlement>(`/compliance/holidays/${entId}/settlement`, body);
}

export async function getHoliday(entId: number) {
    return api.get<HolidayEntitlement>(`/compliance/holidays/${entId}`);
}

export async function saveHolidayDecision(entId: number, facts: HolidayFacts) {
    return api.put<HolidayEntitlement>(`/compliance/holidays/${entId}/decision`, facts);
}

export async function saveHolidaySubstitute(entId: number, body: { substitute_date?: string | null; statement_given_on?: string | null;
                                                                     extension_agreement_date?: string | null; extension_agreement_ref?: string }) {
    return api.put<HolidayEntitlement>(`/compliance/holidays/${entId}/substitute`, body);
}

export async function saveHolidayExternal(entId: number, amount: string | null, reference?: string,
                                          payDate?: string | null, hoursTreatment?: "premium" | "regular" | null) {
    return api.put<HolidayEntitlement>(`/compliance/holidays/${entId}/external`,
                                       { amount, reference, pay_date: payDate || null, hours_treatment: hoursTreatment || null });
}

export type PayrollStoreAssignment = { assign_id: number; user_id: number; pay_location_id: number; pay_location_name: string;
                                       effective_from: string; effective_to: string | null; note: string | null };

export async function listPayrollStores(locationId: number, userId: number) {
    return api.get<{ assignments: PayrollStoreAssignment[]; stores: { location_id: number; name: string }[] }>(
        `/compliance/payroll-stores${qs({ location_id: locationId, user_id: userId })}`);
}

export async function setPayrollStore(locationId: number, body: { user_id: number; pay_location_id: number; effective_from: string; note?: string }) {
    return api.post<PayrollStoreAssignment>("/compliance/payroll-stores", { location_id: locationId, ...body });
}

export function holidayStatementUrl(entId: number, version?: number) {
    return `/api/proxy/compliance/holidays/${entId}/statement${version ? `?version=${version}` : ""}`;
}

export async function listEarningsRecords(locationId: number, userId: number) {
    const res = await api.get<{ records: EarningsRecord[] }>(`/compliance/holiday-earnings${qs({ location_id: locationId, user_id: userId })}`);
    return res.records;
}

export async function addEarningsRecord(locationId: number, body: { user_id: number; kind: "earnings" | "vacation_pay"; start_date: string; end_date: string;
                                                                    regular_wages?: string | null; vacation_pay: string; external_reference: string; note?: string }) {
    return api.post<EarningsRecord>("/compliance/holiday-earnings", { location_id: locationId, ...body });
}

export async function voidEarningsRecord(recordId: number, reason: string) {
    return api.post<EarningsRecord>(`/compliance/holiday-earnings/${recordId}/void`, { reason });
}

export const HOLIDAY_STATUS: Record<HolidayStatus, { label: string; tone: "success" | "warning" | "danger" | "neutral" | "info" }> = {
    ready: { label: "Ready", tone: "success" },
    needs_review: { label: "Needs review", tone: "danger" },
    preview: { label: "Preview", tone: "warning" },
    not_owed: { label: "Not owed", tone: "neutral" },
    resolved_external: { label: "Payroll provider", tone: "info" },
    upcoming: { label: "Upcoming", tone: "info" },
};

export async function getComplianceDashboard(locationId: number) {
    return api.get<ComplianceDashboard>(`/compliance/dashboard${qs({ location_id: locationId })}`);
}

export async function getLaborPolicy(locationId: number) {
    return api.get<LaborPolicy>(`/compliance/policy${qs({ location_id: locationId })}`);
}

export async function saveLaborPolicy(locationId: number, body: Partial<Omit<LaborPolicy, "attendance">> & Partial<AttendanceSettings>) {
    return api.put<LaborPolicy>("/compliance/policy", { location_id: locationId, ...body });
}

export async function getClassification(empId: number) {
    return api.get<Classification>(`/compliance/classification/${empId}`);
}

export async function saveClassification(empId: number, body: Partial<Classification>) {
    return api.put<Classification>(`/compliance/classification/${empId}`, body);
}

export async function listExceptions(locationId: number, filters: { status?: string; kind?: string; user_id?: number; from?: string; to?: string } = {}) {
    const res = await api.get<{ exceptions: AttendanceException[] }>(`/compliance/exceptions${qs({ location_id: locationId, ...filters })}`);
    return res.exceptions;
}

export async function setExceptionStatus(id: number, status: AttendanceException["status"], note?: string) {
    return api.post<AttendanceException>(`/compliance/exceptions/${id}/status`, { status, note });
}

export async function listPayPeriods(locationId: number) {
    return api.get<{ pay_frequency: string; periods: PayPeriod[] }>(`/compliance/pay-periods${qs({ location_id: locationId })}`);
}

export async function getPayPeriod(periodId: number) {
    return api.get<{ period: PayPeriod; summary: PeriodSummary; timesheets: Timesheet[] }>(`/compliance/pay-periods/${periodId}`);
}

export async function approveTimesheet(periodId: number, userId: number) {
    return api.post<Timesheet>(`/compliance/pay-periods/${periodId}/approve`, { user_id: userId });
}

export async function unapproveTimesheet(periodId: number, userId: number) {
    return api.post<Timesheet>(`/compliance/pay-periods/${periodId}/unapprove`, { user_id: userId });
}

export async function closePayPeriod(periodId: number) {
    return api.post<PayPeriod>(`/compliance/pay-periods/${periodId}/close`);
}

export async function reopenPayPeriod(periodId: number, reason: string) {
    return api.post<PayPeriod>(`/compliance/pay-periods/${periodId}/reopen`, { reason });
}

/** Downloads the payroll CSV (closed periods only). */
export async function downloadPayrollCsv(periodId: number) {
    const res = await fetch(`/api/proxy/compliance/pay-periods/${periodId}/export.csv`);
    if (!res.ok) {
        const body = await res.json().catch(() => null);
        throw new Error((body as { error?: string } | null)?.error ?? `Export failed (${res.status})`);
    }
    const disposition = res.headers.get("content-disposition") ?? "";
    const name = /filename="([^"]+)"/.exec(disposition)?.[1] ?? `payroll_${periodId}.csv`;
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    a.click();
    URL.revokeObjectURL(url);
}

export const KIND_LABELS: Record<string, string> = {
    late_arrival: "Late arrival", repeated_lates: "Repeated lates", early_departure: "Left early",
    worked_beyond_shift: "Worked past shift", missed_clock_in: "Missed clock-in", no_show: "No-show",
    missed_clock_out: "Missed clock-out", auto_punch_out: "Auto punch-out", unscheduled_punch: "No shift",
    missed_break: "Missed eating period", approaching_overtime: "Heading into overtime", overtime: "Overtime",
};
