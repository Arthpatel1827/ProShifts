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
    incomplete: number; worked_hours: number; overtime_hours: number;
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
    entries: { entry_id: number; date: string; clock_in: string; clock_out: string; worked_hours: number; overtime_hours: number; auto_punched_out: boolean; corrected: boolean }[];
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
