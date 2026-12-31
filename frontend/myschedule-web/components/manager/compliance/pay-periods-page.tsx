"use client";

import { useState } from "react";
import { CheckCircle2, Download, Lock, RotateCcw, Unlock, Wallet } from "lucide-react";
import { useManager } from "@/components/manager/manager-context";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, FormError, Textarea } from "@/components/ui/form";
import { Badge, Card, CardHeader, EmptyState, ErrorState, Skeleton } from "@/components/ui/primitives";
import { useToast } from "@/components/ui/toast";
import {
    approveTimesheet, closePayPeriod, downloadPayrollCsv, getPayPeriod, listPayPeriods, reopenPayPeriod,
    unapproveTimesheet, type Timesheet,
} from "@/lib/api/compliance";
import { useQuery } from "@/lib/hooks/use-query";
import { cn } from "@/lib/utils";
import { HolidayDialog, OutstandingHolidaysCard, PeriodHolidaysCard, UpcomingHolidaysCard } from "./holiday-review";

/**
 * Pay periods: review each employee's timesheet (scheduled vs worked, overtime, breaks,
 * missing punches, corrections, exceptions), approve it, close the period, export payroll CSV.
 * Closing locks time corrections; only an owner can reopen, with a reason.
 */
export default function PayPeriodsPage() {
    const { location, canApprove, isOwner } = useManager();
    const toast = useToast();
    const locationId = location?.id ?? null;
    const periods = useQuery(locationId ? ["pay-periods", locationId] : null, () => listPayPeriods(locationId!));
    const [pick, setPick] = useState<number | null>(null);
    const periodId = pick ?? periods.data?.periods.find((p) => p.ended && p.status === "open")?.period_id
        ?? periods.data?.periods[0]?.period_id ?? null;
    const detail = useQuery(periodId ? ["pay-period", periodId] : null, () => getPayPeriod(periodId!));
    const [busy, setBusy] = useState<string | null>(null);
    const [reopening, setReopening] = useState(false);
    const [open, setOpen] = useState<Timesheet | null>(null);
    const [holiday, setHoliday] = useState<number | null>(null);
    const [holidayKey, setHolidayKey] = useState(0);

    async function act(key: string, fn: () => Promise<unknown>, done: string) {
        setBusy(key);
        try {
            await fn();
            toast.success(done);
            await Promise.all([detail.refetch(), periods.refetch()]);
        } catch (e) {
            toast.error("Couldn't do that", e instanceof Error ? e.message : undefined);
        } finally {
            setBusy(null);
        }
    }

    const p = detail.data?.period;
    const closed = p?.status === "closed";
    return (
        <div className="space-y-5">
            {periods.error && <ErrorState message={periods.error.message} onRetry={periods.refetch} />}
            {locationId && canApprove && <OutstandingHolidaysCard locationId={locationId} onOpen={setHoliday} refreshKey={holidayKey} />}
            {locationId && <UpcomingHolidaysCard locationId={locationId} onOpen={setHoliday} refreshKey={holidayKey} />}
            <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Pay period">
                {periods.data?.periods.map((x) => (
                    <button key={x.period_id} role="radio" aria-checked={x.period_id === periodId} onClick={() => setPick(x.period_id)}
                            className={cn("rounded-lg border px-3 py-2 text-left text-xs",
                                x.period_id === periodId ? "border-primary bg-primary/5 ring-1 ring-primary" : "border-border hover:bg-muted")}>
                        <span className="block font-semibold">{x.start_date} – {x.end_date}</span>
                        <span className="text-muted-foreground">{x.current ? "Current" : x.status === "closed" ? "Closed" : x.ended ? `Ended · ${x.approved_count} approved` : "Upcoming"}</span>
                    </button>
                ))}
            </div>

            {detail.error && <ErrorState message={detail.error.message} onRetry={detail.refetch} />}
            {detail.loading || !detail.data ? <Skeleton className="h-80" /> : (
                <Card>
                    <CardHeader
                        title={<span className="flex items-center gap-2">{p!.start_date} – {p!.end_date} <Badge tone={closed ? "success" : "neutral"}>{closed ? "Closed" : "Open"}</Badge></span>}
                        description={`${detail.data.summary.approved} of ${detail.data.summary.timesheets} approved · ${detail.data.summary.worked_hours} h worked · ${detail.data.summary.overtime_hours} h overtime`}
                        action={
                            <div className="flex flex-wrap gap-2">
                                {closed && canApprove && (
                                    <Button size="sm" variant="outline" onClick={() => act("csv", () => downloadPayrollCsv(p!.period_id), "Export downloaded")} disabled={busy === "csv"}>
                                        <Download /> Payroll CSV
                                    </Button>
                                )}
                                {closed && isOwner && <Button size="sm" variant="ghost" onClick={() => setReopening(true)}><Unlock /> Reopen</Button>}
                                {!closed && canApprove && (
                                    <Button size="sm" onClick={() => act("close", () => closePayPeriod(p!.period_id), "Pay period closed")}
                                            disabled={busy === "close" || !p!.ended}
                                            title={p!.ended ? undefined : "Close after the period's last day"}>
                                        <Lock /> Close period
                                    </Button>
                                )}
                            </div>
                        }
                    />
                    {!detail.data.timesheets.length ? (
                        <EmptyState icon={Wallet} title="No time in this period" description="Timesheets appear once staff clock in." />
                    ) : (
                        <div className="overflow-x-auto">
                            <table className="w-full text-sm">
                                <thead className="border-y border-border bg-muted/40 text-left text-xs text-muted-foreground">
                                    <tr>
                                        <th className="px-4 py-2">Employee</th>
                                        <th className="px-4 py-2 text-right">Scheduled</th><th className="px-4 py-2 text-right">Worked</th>
                                        <th className="px-4 py-2 text-right">Regular</th><th className="px-4 py-2 text-right">Overtime</th>
                                        <th className="px-4 py-2 text-right">Payable</th><th className="px-4 py-2 text-right">Holiday $</th>
                                        <th className="px-4 py-2 text-right">Total $</th><th className="px-4 py-2">Needs attention</th><th className="px-4 py-2" />
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-border">
                                    {detail.data.timesheets.map((t) => (
                                        <tr key={t.user_id}>
                                            <td className="px-4 py-2"><button className="font-medium hover:underline" onClick={() => setOpen(t)}>{t.name}</button></td>
                                            <td className="px-4 py-2 text-right tabular-nums">{t.scheduled_hours.toFixed(2)}</td>
                                            <td className="px-4 py-2 text-right tabular-nums">{t.worked_hours.toFixed(2)}</td>
                                            <td className="px-4 py-2 text-right tabular-nums">{t.regular_hours.toFixed(2)}</td>
                                            <td className="px-4 py-2 text-right tabular-nums">{t.overtime_hours.toFixed(2)}</td>
                                            <td className="px-4 py-2 text-right tabular-nums font-medium">{t.payable_hours.toFixed(2)}</td>
                                            <td className="px-4 py-2 text-right tabular-nums">{t.holiday_pay && Number(t.holiday_pay) ? `$${t.holiday_pay}` : "—"}
                                                {!!t.holiday_blockers?.length && <div className="text-xs text-warning">+ holiday pay in review</div>}</td>
                                            <td className="px-4 py-2 text-right tabular-nums">{t.total_pay ? `$${t.total_pay}` : "—"}
                                                {t.total_pay && !t.approved && !!t.holiday_blockers?.length && <div className="text-xs text-warning" title="Excludes public holiday pay still in review">provisional</div>}
                                                {t.approved && t.changed_since_approval && <div className="text-xs text-warning" title={`Approved total $${t.approved_totals?.total_pay}`}>approved ${t.approved_totals?.total_pay}</div>}</td>
                                            <td className="px-4 py-2"><Attention t={t} /></td>
                                            <td className="px-4 py-2 text-right">
                                                {t.approved ? (
                                                    <span className="inline-flex items-center gap-1 text-xs text-success"><CheckCircle2 className="size-4" />Approved
                                                        {!closed && canApprove && <Button size="sm" variant="ghost" onClick={() => act(`u${t.user_id}`, () => unapproveTimesheet(p!.period_id, t.user_id), "Approval removed")}><RotateCcw /></Button>}
                                                    </span>
                                                ) : !closed && canApprove ? (
                                                    <Button size="sm" variant="outline" disabled={busy === `a${t.user_id}` || t.can_approve === false}
                                                            title={t.can_approve === false ? (t.approval_blockers ?? [])[0] : undefined}
                                                            onClick={() => act(`a${t.user_id}`, () => approveTimesheet(p!.period_id, t.user_id), `${t.name} approved`)}>
                                                        Approve
                                                    </Button>
                                                ) : null}
                                            </td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    )}
                    {p!.history.length > 0 && (
                        <ul className="border-t border-border px-5 py-3 text-xs text-muted-foreground">
                            {p!.history.filter((h) => h.action === "closed" || h.action === "reopened").map((h, i) => (
                                <li key={i}>{h.action === "closed" ? "Closed" : "Reopened"} {new Date(h.at).toLocaleString()}{h.reason ? `: ${h.reason}` : ""}</li>
                            ))}
                        </ul>
                    )}
                </Card>
            )}
            {detail.data && <PeriodHolidaysCard timesheets={detail.data.timesheets} onOpen={setHoliday} />}
            <TimesheetDialog sheet={open} onClose={() => setOpen(null)} />
            {locationId && (
                <HolidayDialog key={holiday ?? 0} entId={holiday} locationId={locationId} canDecide={canApprove} canRecordEarnings={isOwner}
                               onClose={() => setHoliday(null)} onChanged={() => { setHolidayKey((k) => k + 1); detail.refetch(); }} />
            )}
            {reopening && p && (
                <ReopenDialog onClose={() => setReopening(false)}
                              onSave={(reason) => act("reopen", () => reopenPayPeriod(p.period_id, reason), "Pay period reopened").then(() => setReopening(false))} />
            )}
        </div>
    );
}

function Attention({ t }: { t: Timesheet }) {
    const items: [string, "danger" | "warning"][] = [];
    if (t.missing_punches.length) items.push([`${t.missing_punches.length} missing punch`, "danger"]);
    if (t.open_exceptions) items.push([`${t.open_exceptions} exception${t.open_exceptions > 1 ? "s" : ""}`, "warning"]);
    if (t.unresolved_compliance) items.push([`${t.unresolved_compliance} rule issue${t.unresolved_compliance > 1 ? "s" : ""}`, "warning"]);
    if (t.manager_corrections) items.push([`${t.manager_corrections} correction${t.manager_corrections > 1 ? "s" : ""}`, "warning"]);
    if (t.holiday_blockers?.length) items.push(["Public holiday: review", "danger"]);
    if (!items.length) return <span className="text-xs text-muted-foreground">—</span>;
    return <div className="flex flex-wrap gap-1">{items.map(([label, tone]) => <Badge key={label} tone={tone}>{label}</Badge>)}</div>;
}

function TimesheetDialog({ sheet, onClose }: { sheet: Timesheet | null; onClose: () => void }) {
    return (
        <Dialog open={!!sheet} onOpenChange={(o) => !o && onClose()} title={sheet ? `Timesheet: ${sheet.name}` : ""}
                description={sheet ? `${sheet.worked_hours} h worked, ${sheet.overtime_hours} h overtime, ${sheet.unpaid_eating_minutes} min unpaid eating periods` : undefined}>
            {sheet && (
                <div className="space-y-4 text-sm">
                    {sheet.total_pay && (
                        <p className="rounded-md bg-muted/50 px-3 py-2 text-xs tabular-nums">
                            {sheet.approved ? "Recalculated now: " : sheet.holiday_blockers?.length ? "Provisional: " : ""}
                            Regular ${sheet.regular_pay} · Overtime ${sheet.overtime_pay} · Holiday premium ${sheet.premium_pay} ({sheet.premium_hours ?? 0} h at 1.5×)
                            · Public holiday pay ${sheet.holiday_pay} · <b>Total ${sheet.total_pay}</b>
                        </p>
                    )}
                    {sheet.approved && sheet.approved_totals && (
                        <p className={`rounded-md px-3 py-2 text-xs tabular-nums ${sheet.changed_since_approval ? "border border-warning/40 bg-warning/10" : "bg-muted/50"}`}>
                            <b>Approved{sheet.approved_at ? ` ${new Date(sheet.approved_at).toLocaleDateString()}` : ""}</b> (what the payroll export uses):
                            Regular ${sheet.approved_totals.regular_pay ?? "—"} · Overtime ${sheet.approved_totals.overtime_pay ?? "—"} · Premium ${sheet.approved_totals.premium_pay ?? "—"}
                            · Public holiday pay ${sheet.approved_totals.holiday_pay ?? "—"} · <b>Total ${sheet.approved_totals.total_pay ?? "—"}</b>
                            {sheet.changed_since_approval && " — the records changed since approval; unapprove and approve again to update it."}
                        </p>
                    )}
                    {!sheet.approved && !!sheet.approval_blockers?.length && (
                        <ul className="rounded-md border border-warning/40 bg-warning/10 p-3 text-xs">
                            {sheet.approval_blockers.map((b, i) => <li key={i}>{b}</li>)}</ul>
                    )}
                    <table className="w-full">
                        <thead className="text-left text-xs text-muted-foreground"><tr><th>Date</th><th>In</th><th>Out</th><th className="pl-3 text-right">Worked</th><th className="pl-3 text-right" title="Actual minutes worked / payable minutes after rounding">Actual / payable min</th><th className="pl-3 text-right">OT</th></tr></thead>
                        <tbody>
                            {sheet.entries.map((e) => (
                                <tr key={e.entry_id} className="border-t border-border">
                                    <td className="py-1">{e.date}{e.holiday && <Badge tone="info" className="ml-1">{e.holiday}{e.premium_hours ? " 1.5×" : ""}</Badge>}</td>
                                    <td>{new Date(e.clock_in).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</td>
                                    <td>{new Date(e.clock_out).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}{e.auto_punched_out && <Badge tone="danger" className="ml-1">auto</Badge>}{e.corrected && <Badge tone="warning" className="ml-1">corrected</Badge>}</td>
                                    <td className="pl-3 text-right tabular-nums">{e.worked_hours.toFixed(2)}</td>
                                    <td className={`pl-3 text-right tabular-nums whitespace-nowrap ${e.payable_minutes !== undefined && e.payable_minutes !== e.actual_minutes ? "text-warning" : ""}`}>
                                        {e.actual_minutes ?? "—"} / {e.payable_minutes ?? "—"}</td>
                                    <td className="pl-3 text-right tabular-nums">{e.overtime_hours.toFixed(2)}</td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                    {sheet.compliance_findings.length > 0 && (
                        <div>
                            <p className="mb-1 text-xs font-semibold uppercase text-muted-foreground">Rule checks</p>
                            <ul className="space-y-1">
                                {sheet.compliance_findings.map((f, i) => (
                                    <li key={i} className="text-xs"><Badge tone={f.severity === "exception" ? "danger" : f.severity === "warning" ? "warning" : "info"}>{f.title}</Badge> {f.date}: {f.detail}{" "}
                                        <a className="text-primary underline" href={f.source_url} target="_blank" rel="noreferrer">{f.source}</a></li>
                                ))}
                            </ul>
                        </div>
                    )}
                </div>
            )}
        </Dialog>
    );
}

function ReopenDialog({ onClose, onSave }: { onClose: () => void; onSave: (reason: string) => Promise<unknown> }) {
    const [reason, setReason] = useState("");
    const [error, setError] = useState<string | null>(null);
    return (
        <Dialog open onOpenChange={(o) => !o && onClose()} title="Reopen this pay period?"
                description="Time in it can be corrected again. The reason is kept in the period's history."
                footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
                    <Button disabled={reason.trim().length < 3} onClick={() => onSave(reason).catch((e) => setError(e instanceof Error ? e.message : "Failed"))}>Reopen</Button></>}>
            <Field label="Reason" htmlFor="reopen-reason"><Textarea id="reopen-reason" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Sam's Tuesday clock-out was wrong" /></Field>
            <FormError message={error} />
        </Dialog>
    );
}
