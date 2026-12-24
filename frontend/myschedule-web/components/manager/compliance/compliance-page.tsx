"use client";

import { useState } from "react";
import { AlertTriangle, Clock, Coffee, ExternalLink, ShieldCheck, Timer, UserCheck, Users } from "lucide-react";
import { useManager } from "@/components/manager/manager-context";
import Link from "next/link";
import { Button, buttonVariants } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, FormError, Input, Select, Textarea } from "@/components/ui/form";
import { Badge, Card, CardHeader, EmptyState, ErrorState, Skeleton, Stat } from "@/components/ui/primitives";
import { useToast } from "@/components/ui/toast";
import {
    getClassification, getComplianceDashboard, KIND_LABELS, listExceptions, saveClassification, setExceptionStatus,
    type AttendanceException, type Classification, type HoursRow,
} from "@/lib/api/compliance";
import { listStaff } from "@/lib/api/team";
import { useQuery } from "@/lib/hooks/use-query";
import { dateKeyIn, formatDate, formatTime, todayKey } from "@/lib/format";
import { cn } from "@/lib/utils";

const TABS = [
    { id: "overview", label: "Overview" },
    { id: "exceptions", label: "Exceptions" },
    { id: "hours", label: "Hours and overtime" },
] as const;

const SEVERITY_TONE = { exception: "danger", warning: "warning", info: "info" } as const;
const STATUS_TONE = { open: "danger", acknowledged: "warning", resolved: "success", dismissed: "neutral" } as const;

/**
 * Workforce compliance for one store: attendance right now, eating periods, hours and overtime
 * from real punches, attendance exceptions to review, and pay periods. Checked against Ontario's
 * Employment Standards Act; ProShifts flags, a manager decides.
 */
export default function CompliancePage() {
    const { location, timezone: tz } = useManager();
    const locationId = location?.id ?? null;
    const [tab, setTab] = useState<(typeof TABS)[number]["id"]>("overview");
    const dash = useQuery(locationId ? ["compliance-dashboard", locationId] : null, () => getComplianceDashboard(locationId!));

    return (
        <div className="space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <div role="tablist" aria-label="Compliance view" className="inline-flex rounded-lg border border-border bg-card p-0.5">
                    {TABS.map((t) => (
                        <button key={t.id} role="tab" aria-selected={tab === t.id} onClick={() => setTab(t.id)}
                                className={cn("rounded-md px-3 py-1.5 text-sm font-medium transition-colors",
                                    tab === t.id ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground")}>
                            {t.label}
                            {t.id === "exceptions" && dash.data?.open_exception_total ? (
                                <span className="ml-1.5 rounded-full bg-destructive px-1.5 text-[11px] text-white">{dash.data.open_exception_total}</span>
                            ) : null}
                        </button>
                    ))}
                </div>
                <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
                    <ShieldCheck className="size-4" /> Ontario rules (ESA 2000). ProShifts flags records for review; it isn&apos;t legal advice.
                </p>
            </div>

            {dash.error && <ErrorState message={dash.error.message} onRetry={dash.refetch} />}
            {tab === "overview" && (dash.loading || !dash.data ? <Skeleton className="h-96" /> : <Overview data={dash.data} tz={tz} />)}
            {tab === "exceptions" && locationId && <Exceptions locationId={locationId} onChanged={dash.refetch} />}
            {tab === "hours" && (dash.loading || !dash.data ? <Skeleton className="h-96" />
                : <Hours rows={dash.data.hours} total={dash.data.overtime_cost_total} />)}
        </div>
    );
}

function Overview({ data, tz }: { data: NonNullable<ReturnType<typeof useQuery<Awaited<ReturnType<typeof getComplianceDashboard>>>>["data"]>; tz: string }) {
    const a = data.attendance, b = data.breaks;
    const current = data.periods.find((p) => p.current);
    const previous = data.periods.find((p) => !p.current);
    return (
        <div className="space-y-5">
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
                <Stat label="Working now" value={a.working.length} tone="success" />
                <Stat label="Not clocked in" value={a.not_clocked_in.length} tone={a.not_clocked_in.length ? "danger" : undefined} />
                <Stat label="Eating period due or overdue" value={b.approaching.length + b.overdue.length} tone={b.overdue.length ? "danger" : b.approaching.length ? "warning" : undefined} />
                <Stat label="Open exceptions" value={data.open_exception_total} tone={data.open_exception_total ? "warning" : undefined} />
            </div>

            <div className="grid gap-5 lg:grid-cols-2">
                <Card>
                    <CardHeader title="Attendance today" description="From real punches; shifts only say who is expected." />
                    <div className="divide-y divide-border">
                        <Group icon={UserCheck} title="Working" empty="Nobody is clocked in.">
                            {a.working.map((w) => (
                                <Row key={w.entry_id} name={w.name} right={w.on_break ? <Badge tone="warning">On break</Badge> : <span>since {sinceLabel(w.since, tz)}</span>} />
                            ))}
                        </Group>
                        <Group icon={AlertTriangle} title="Not clocked in" empty="Everyone on shift has clocked in.">
                            {a.not_clocked_in.map((r) => (
                                <Row key={`${r.shift_id}-${r.user_id}`} name={r.name} right={<Badge tone="danger">{minutesLabel(r.minutes_late ?? 0)} late</Badge>} />
                            ))}
                        </Group>
                        <Group icon={Clock} title="Expected later" empty="No more shifts today.">
                            {a.expected.map((r) => (
                                <Row key={`${r.shift_id}-${r.user_id}`} name={r.name} right={<span>{formatTime(r.start, tz)}</span>} />
                            ))}
                        </Group>
                        <Group icon={Timer} title="Missed clock-out" empty="No missed clock-outs.">
                            {[
                                ...a.working.filter((w) => w.minutes_past_shift_end != null && !a.missed_clock_out.some((e) => e.entry_id === w.entry_id)).map((w) => (
                                    <Row key={`live-${w.entry_id}`} name={w.name} right={<Badge tone="danger">Shift ended {minutesLabel(w.minutes_past_shift_end ?? 0)} ago</Badge>} />
                                )),
                                ...a.missed_clock_out.map((e) => <Row key={e.exception_id} name={e.name} right={<Badge tone="danger">{e.title}</Badge>} />),
                            ]}
                        </Group>
                    </div>
                </Card>

                <div className="space-y-5">
                    <Card>
                        <CardHeader title="Eating periods" description="30 minutes before 5 hours of work (ESA s. 20)." />
                        <div className="divide-y divide-border">
                            <Group icon={Coffee} title="Overdue" empty="None overdue.">
                                {b.overdue.map((w) => <Row key={w.entry_id} name={w.name} right={<Badge tone="danger">{minutesLabel(w.minutes_since_eating)} without a break</Badge>} />)}
                            </Group>
                            <Group icon={Coffee} title="Due soon" empty="None due in the next half hour.">
                                {b.approaching.map((w) => <Row key={w.entry_id} name={w.name} right={<span>by {formatTime(w.eating_due_at, tz)}</span>} />)}
                            </Group>
                            <Group icon={AlertTriangle} title="Missed today" empty="None missed today.">
                                {b.missed_today.map((e) => <Row key={e.exception_id} name={e.name} right={<Badge tone="danger">missed</Badge>} />)}
                            </Group>
                        </div>
                    </Card>
                    <Card>
                        <CardHeader title="Timesheets" description="Approve each timesheet, then close the period." action={<Link href="/manager/pay-periods" className={buttonVariants({ variant: "outline", size: "sm" })}>Open pay periods</Link>} />
                        <div className="grid grid-cols-2 gap-3 p-5 pt-0 text-sm">
                            {[previous, current].filter(Boolean).map((p) => (
                                <div key={p!.period_id} className="rounded-lg border border-border p-3">
                                    <p className="font-medium">{p!.current ? "This period" : "Last period"} <Badge tone={p!.status === "closed" ? "success" : "neutral"}>{p!.status}</Badge></p>
                                    <p className="text-xs text-muted-foreground">{p!.start_date} – {p!.end_date}</p>
                                    <p className="mt-2 text-xs">{p!.summary.approved} of {p!.summary.timesheets} approved</p>
                                    {p!.summary.with_exceptions > 0 && <p className="text-xs text-destructive">{p!.summary.with_exceptions} with exceptions</p>}
                                    {p!.summary.incomplete > 0 && <p className="text-xs text-destructive">{p!.summary.incomplete} with missing punches</p>}
                                </div>
                            ))}
                        </div>
                    </Card>
                </div>
            </div>
            <p className="text-xs text-muted-foreground">{data.disclaimer}</p>
        </div>
    );
}

function Group({ icon: Icon, title, empty, children }: { icon: typeof Users; title: string; empty: string; children: React.ReactNode[] }) {
    return (
        <div className="px-5 py-3">
            <p className="mb-1.5 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground"><Icon className="size-3.5" />{title}</p>
            {children.length ? <ul className="space-y-1">{children}</ul> : <p className="text-sm text-muted-foreground">{empty}</p>}
        </div>
    );
}

function Row({ name, right }: { name: string; right: React.ReactNode }) {
    return <li className="flex items-center justify-between gap-3 text-sm"><span className="font-medium">{name}</span><span className="text-xs text-muted-foreground">{right}</span></li>;
}

function Exceptions({ locationId, onChanged }: { locationId: number; onChanged: () => void }) {
    const toast = useToast();
    const { canApprove } = useManager();
    const [status, setStatus] = useState("open,acknowledged");
    const [kind, setKind] = useState("");
    const list = useQuery(["exceptions", locationId, status, kind], () => listExceptions(locationId, { status: status || undefined, kind: kind || undefined }));
    const [closing, setClosing] = useState<AttendanceException | null>(null);

    async function change(e: AttendanceException, to: AttendanceException["status"], note?: string) {
        try {
            const updated = await setExceptionStatus(e.exception_id, to, note);
            list.setData((prev = []) => prev.map((x) => (x.exception_id === e.exception_id ? updated : x)));
            onChanged();
            toast.success("Updated");
            return true;
        } catch (err) {
            toast.error("Couldn't update", err instanceof Error ? err.message : undefined);
            return false;
        }
    }

    return (
        <Card>
            <div className="flex flex-wrap items-end gap-3 border-b border-border p-4">
                <Field label="Status" htmlFor="exc-status">
                    <Select id="exc-status" value={status} onChange={(e) => setStatus(e.target.value)}>
                        <option value="open,acknowledged">Needs review</option>
                        <option value="resolved,dismissed">Closed</option>
                        <option value="">All</option>
                    </Select>
                </Field>
                <Field label="Type" htmlFor="exc-kind">
                    <Select id="exc-kind" value={kind} onChange={(e) => setKind(e.target.value)}>
                        <option value="">All types</option>
                        {Object.entries(KIND_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                    </Select>
                </Field>
            </div>
            {list.error && <ErrorState message={list.error.message} onRetry={list.refetch} />}
            {list.loading ? <Skeleton className="m-4 h-40" /> : !list.data?.length ? (
                <EmptyState icon={ShieldCheck} title="Nothing to review" description="Late arrivals, missed punches and missed eating periods appear here." />
            ) : (
                <ul className="divide-y divide-border">
                    {list.data.map((e) => (
                        <li key={e.exception_id} className="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
                            <Badge tone={SEVERITY_TONE[e.severity]}>{KIND_LABELS[e.kind] ?? e.title}</Badge>
                            <div className="min-w-0 flex-1">
                                <p><span className="font-medium">{e.name}</span> {e.description}</p>
                                <p className="text-xs text-muted-foreground">{e.occurred_on}{e.resolution_note ? ` · ${e.resolution_note}` : ""}</p>
                            </div>
                            <Badge tone={STATUS_TONE[e.status]}>{e.status}</Badge>
                            {e.status === "open" && <Button size="sm" variant="ghost" onClick={() => change(e, "acknowledged")}>Acknowledge</Button>}
                            {canApprove && (e.status === "open" || e.status === "acknowledged") && (
                                <Button size="sm" variant="outline" onClick={() => setClosing(e)}>Resolve</Button>
                            )}
                            {canApprove && (e.status === "resolved" || e.status === "dismissed") && (
                                <Button size="sm" variant="ghost" onClick={() => change(e, "open")}>Reopen</Button>
                            )}
                        </li>
                    ))}
                </ul>
            )}
            <ResolveDialog exception={closing} onClose={() => setClosing(null)}
                           onSave={async (to, note) => { if (closing && (await change(closing, to, note))) setClosing(null); }} />
        </Card>
    );
}

function ResolveDialog({ exception, onClose, onSave }: {
    exception: AttendanceException | null; onClose: () => void;
    onSave: (to: "resolved" | "dismissed", note: string) => Promise<void>;
}) {
    return <ResolveBody key={exception?.exception_id ?? "none"} exception={exception} onClose={onClose} onSave={onSave} />;
}

function ResolveBody({ exception, onClose, onSave }: Parameters<typeof ResolveDialog>[0]) {
    const [note, setNote] = useState("");
    const [to, setTo] = useState<"resolved" | "dismissed">("resolved");
    const [busy, setBusy] = useState(false);
    return (
        <Dialog open={!!exception} onOpenChange={(o) => !o && onClose()} title="Close this exception"
                description={exception ? `${exception.name}: ${exception.description}` : undefined}
                footer={<>
                    <Button variant="ghost" onClick={onClose}>Cancel</Button>
                    <Button disabled={busy || note.trim().length < 2} onClick={async () => { setBusy(true); await onSave(to, note); setBusy(false); }}>Save</Button>
                </>}>
            <div className="space-y-3">
                <Field label="Outcome" htmlFor="res-to">
                    <Select id="res-to" value={to} onChange={(e) => setTo(e.target.value as "resolved" | "dismissed")}>
                        <option value="resolved">Resolved (dealt with)</option>
                        <option value="dismissed">Dismissed (not a real problem)</option>
                    </Select>
                </Field>
                <Field label="Note (kept in the history)" htmlFor="res-note">
                    <Textarea id="res-note" value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. Called in sick; shift covered by Ria" />
                </Field>
            </div>
        </Dialog>
    );
}

function Hours({ rows, total }: { rows: HoursRow[]; total: string }) {
    const { canApprove } = useManager();
    const [editing, setEditing] = useState<HoursRow | null>(null);
    return (
        <Card>
            <CardHeader title="Hours this work week" description={`Worked hours from punches. Overtime after 44 hours at 1.5 times (ESA s. 22). Estimated overtime cost: $${total}.`} />
            {!rows.length ? <EmptyState icon={Users} title="No staff yet" description="Employees at this store appear here." /> : (
                <div className="overflow-x-auto">
                    <table className="w-full text-sm">
                        <thead className="border-y border-border bg-muted/40 text-left text-xs text-muted-foreground">
                            <tr><th className="px-4 py-2">Employee</th><th className="px-4 py-2 text-right">Worked</th><th className="px-4 py-2 text-right">Overtime</th><th className="px-4 py-2 text-right">Projected</th><th className="px-4 py-2 text-right">Overtime cost</th><th className="px-4 py-2">Status</th><th className="px-4 py-2" /></tr>
                        </thead>
                        <tbody className="divide-y divide-border">
                            {rows.map((r) => (
                                <tr key={r.user_id}>
                                    <td className="px-4 py-2 font-medium">{r.name}{r.exceptions > 0 && <Badge tone="danger" className="ml-2">{r.exceptions} rule {r.exceptions === 1 ? "issue" : "issues"}</Badge>}</td>
                                    <td className="px-4 py-2 text-right tabular-nums">{r.worked_hours.toFixed(2)} h</td>
                                    <td className="px-4 py-2 text-right tabular-nums">{r.overtime_hours.toFixed(2)} h</td>
                                    <td className="px-4 py-2 text-right tabular-nums">{r.projected_hours != null ? `${r.projected_hours} h` : "—"}</td>
                                    <td className="px-4 py-2 text-right tabular-nums">{r.overtime_cost ? `$${r.overtime_cost}` : "—"}</td>
                                    <td className="px-4 py-2">{r.exempt ? <Badge tone="neutral">Exempt</Badge> : <Badge tone={r.status === "overtime" ? "danger" : r.status === "approaching" ? "warning" : "success"}>{r.status === "ok" ? "OK" : r.status === "approaching" ? "Near 44 h" : "In overtime"}</Badge>}</td>
                                    <td className="px-4 py-2 text-right">{canApprove && <Button size="sm" variant="ghost" onClick={() => setEditing(r)}>Classification</Button>}</td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>
            )}
            {editing && <ClassificationDialog row={editing} onClose={() => setEditing(null)} />}
        </Card>
    );
}

const CLASSES = {
    standard: "Standard employee",
    manager_supervisor: "Manager or supervisor (no overtime or hours limits; keeps eating periods)",
    it_professional: "IT professional (no overtime, hours limits or eating periods)",
} as const;

// The legal test behind each exemption (O. Reg. 285/01). The server enforces it; this is the wording shown.
const DUTIES_TEST: Record<"manager_supervisor" | "it_professional", string> = {
    manager_supervisor: "Exempt only if this person's work is supervisory or managerial, and other tasks (cooking, serving, cash) happen only now and then, not as a regular part of the job (O. Reg. 285/01 s. 4(1)(b), 8(b)). A title alone is not enough.",
    it_professional: "Exempt only if this person is an information technology professional as defined in O. Reg. 285/01 s. 1, working on computer-based information systems with specialized knowledge and professional judgment. Helping with the POS or tablets does not qualify.",
};

function ClassificationDialog({ row, onClose }: { row: HoursRow; onClose: () => void }) {
    const { location } = useManager();
    const toast = useToast();
    const empId = useQuery(location ? ["emp-of", row.user_id, location.id] : null, async () => {
        const staff = await listStaff(location!.id);
        return staff.find((s) => s.user_id === row.user_id)?.emp_id ?? null;
    });
    const cls = useQuery(empId.data ? ["classification", empId.data] : null, () => getClassification(empId.data!));
    return (
        <Dialog open onOpenChange={(o) => !o && onClose()} title={`Classification: ${row.name}`}
                description="Exemptions follow O. Reg. 285/01. Agreements must be signed in writing or electronically.">
            {empId.error || cls.error ? <ErrorState message={(empId.error ?? cls.error)!.message} /> :
                !cls.data ? <Skeleton className="h-48" /> :
                    <ClassificationForm initial={cls.data} onSaved={() => { toast.success("Saved"); onClose(); }} />}
        </Dialog>
    );
}

function ClassificationForm({ initial, onSaved }: { initial: Classification; onSaved: () => void }) {
    const [v, setV] = useState(initial);
    const [error, setError] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const set = <K extends keyof Classification>(k: K, val: Classification[K]) => setV((s) => ({ ...s, [k]: val }));
    // An exemption needs its duties confirmed when it's new, or when an old one was never confirmed.
    const needsConfirm = v.labor_classification !== "standard"
        && (v.labor_classification !== initial.labor_classification || !initial.classification_confirmed);
    async function save() {
        setBusy(true);
        setError(null);
        try {
            await saveClassification(v.emp_id, v);
            onSaved();
        } catch (e) {
            setError(e instanceof Error ? e.message : "Couldn't save");
        } finally {
            setBusy(false);
        }
    }
    return (
        <div className="space-y-3">
            <Field label="Classification" htmlFor="cls">
                <Select id="cls" value={v.labor_classification} onChange={(e) => {
                    const next = e.target.value as Classification["labor_classification"];
                    setV((s) => ({ ...s, labor_classification: next, duties_confirmed: false,
                                   duties_basis: next === initial.labor_classification ? initial.classification_basis ?? "" : "" }));
                }}>
                    {Object.entries(CLASSES).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
                </Select>
            </Field>
            {v.labor_classification !== "standard" && (
                <div className="space-y-2 rounded-md border border-border bg-muted/40 p-3 text-sm">
                    <p className="font-medium">{DUTIES_TEST[v.labor_classification]}</p>
                    {needsConfirm ? (
                        <>
                            <Field label="What does this person actually do? (recorded with your name)" htmlFor="basis">
                                <textarea id="basis" rows={3} className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                                          value={v.duties_basis ?? ""} onChange={(e) => set("duties_basis", e.target.value)}
                                          placeholder="e.g. Runs the evening shift: schedules, approvals, cash-out. Covers the line only when someone is sick." />
                            </Field>
                            <label className="flex items-start gap-2"><input type="checkbox" className="mt-0.5 size-4 accent-[var(--color-primary)]" checked={!!v.duties_confirmed} onChange={(e) => set("duties_confirmed", e.target.checked)} />
                                <span>I confirm this person&rsquo;s duties meet this test. Until confirmed, the full hours, rest and overtime rules apply.</span></label>
                        </>
                    ) : (
                        <p className="text-muted-foreground">Confirmed{initial.classification_confirmed_at ? ` on ${initial.classification_confirmed_at.slice(0, 10)}` : ""}: {initial.classification_basis}</p>
                    )}
                </div>
            )}
            <div className="grid grid-cols-2 gap-3">
                <Field label="Agreed daily hours (over 8)" htmlFor="dha"><Input id="dha" type="number" min={8} max={24} step={0.5} value={v.daily_hours_agreement ?? ""} onChange={(e) => set("daily_hours_agreement", e.target.value ? Number(e.target.value) : null)} /></Field>
                <Field label="Agreed weekly hours (over 48)" htmlFor="wha"><Input id="wha" type="number" min={48} max={168} value={v.weekly_hours_agreement ?? ""} onChange={(e) => set("weekly_hours_agreement", e.target.value ? Number(e.target.value) : null)} /></Field>
            </div>
            <div className="grid grid-cols-2 gap-3">
                <Field label="Vacation pay is paid" htmlFor="vpm" hint="Used for public holiday pay; never assumed">
                    <Select id="vpm" value={v.vacation_pay_method ?? ""} onChange={(e) => set("vacation_pay_method", (e.target.value || null) as Classification["vacation_pay_method"])}>
                        <option value="">Not recorded</option>
                        <option value="each_pay">With each pay (percentage)</option>
                        <option value="when_taken">When vacation is taken</option>
                    </Select>
                </Field>
                <Field label="Vacation pay %" htmlFor="vpp" hint="At least 4% (6% after 5 years)">
                    <Input id="vpp" type="number" min={4} max={20} step={0.01} disabled={v.vacation_pay_method !== "each_pay"}
                           value={v.vacation_pay_percent ?? ""} onChange={(e) => set("vacation_pay_percent", e.target.value ? Number(e.target.value) : null)} />
                </Field>
            </div>
            <Field label="Birth date (minimum age and student rate checks)" htmlFor="bd"><Input id="bd" type="date" value={v.birth_date ?? ""} onChange={(e) => set("birth_date", e.target.value || null)} /></Field>
            {([["is_student", "Student (student minimum wage may apply)"], ["split_eating_agreement", "Agreed to split the eating period into two"],
               ["short_rest_agreement", "Agreed to less than 8 hours between shifts"],
               ["overtime_eligible", "Overtime switch (Ontario overtime still applies unless an exemption is confirmed)"]] as const).map(([k, label]) => (
                <label key={k} className="flex items-center gap-2 text-sm"><input type="checkbox" className="size-4 accent-[var(--color-primary)]" checked={v[k]} onChange={(e) => set(k, e.target.checked)} />{label}</label>
            ))}
            <FormError message={error} />
            <div className="flex justify-end gap-2"><Button onClick={save} disabled={busy}>{busy ? "Saving…" : "Save"}</Button></div>
            <p className="flex items-center gap-1 text-xs text-muted-foreground"><ExternalLink className="size-3" />Every change is recorded with who made it.</p>
        </div>
    );
}

/** "6 h 55 min" / "45 min" — easier to read than raw minutes. */
function minutesLabel(total: number): string {
    const m = Math.max(0, Math.round(total));
    const h = Math.floor(m / 60);
    const r = m % 60;
    if (!h) return `${r} min`;
    return r ? `${h} h ${r} min` : `${h} h`;
}

/** Time only when it is today in the store's zone; otherwise include the date. */
function sinceLabel(iso: string, tz: string): string {
    if (dateKeyIn(iso, tz) === todayKey(tz)) return formatTime(iso, tz);
    return `${formatDate(iso, { month: "short", day: "numeric" }, tz)}, ${formatTime(iso, tz)}`;
}
