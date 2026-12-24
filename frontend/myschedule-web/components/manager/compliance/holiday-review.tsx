"use client";

import { useEffect, useState } from "react";
import { CalendarDays, ExternalLink, Printer } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, FormError, Input, Select, Textarea } from "@/components/ui/form";
import { Badge, Card, CardHeader } from "@/components/ui/primitives";
import { useToast } from "@/components/ui/toast";
import {
    addEarningsRecord, getHoliday, HOLIDAY_STATUS, holidayStatementUrl, listEarningsRecords, listHolidays,
    saveHolidayDecision, saveHolidayExternal, saveHolidaySubstitute, voidEarningsRecord,
    type EarningsRecord, type HolidayEntitlement, type HolidayFacts, type HolidayItem, type Lookback, type Timesheet,
} from "@/lib/api/compliance";
import { useQuery } from "@/lib/hooks/use-query";

/**
 * Public holiday pay review (ESA Part X). ProShifts decides nothing on its own that the law needs a
 * person to establish: whether the day is ordinarily worked, agreements, reasonable cause. It shows
 * the evidence, asks for those facts, and explains every amount (window, earnings, vacation pay, / 20).
 */
const money = (v: string | null | undefined) => (v == null ? "—" : `$${Number(v).toFixed(2)}`);

export function HolidayStatusBadge({ status }: { status: HolidayEntitlement["status"] }) {
    const s = HOLIDAY_STATUS[status];
    return <Badge tone={s.tone}>{s.label}</Badge>;
}

/** Holidays touching this pay period, across its timesheets. */
export function PeriodHolidaysCard({ timesheets, onOpen }: { timesheets: Timesheet[]; onOpen: (id: number) => void }) {
    const items: HolidayItem[] = timesheets.flatMap((t) => t.holidays ?? []);
    if (!items.length) return null;
    const review = items.filter((i) => i.status === "needs_review" || i.status === "preview").length;
    return (
        <Card>
            <CardHeader title={<span className="flex items-center gap-2"><CalendarDays className="size-4" />Public holidays in this period</span>}
                        description={review ? `${review} need review before these timesheets can be approved` : "Every holiday amount is explained below"} />
            <div className="overflow-x-auto">
                <table className="w-full text-sm">
                    <thead className="border-y border-border bg-muted/40 text-left text-xs text-muted-foreground">
                        <tr>
                            <th className="px-4 py-2">Employee</th><th className="px-4 py-2">Holiday</th><th className="px-4 py-2">Decision</th>
                            <th className="px-4 py-2">Lookback weeks</th><th className="px-4 py-2 text-right">Regular wages</th>
                            <th className="px-4 py-2 text-right">Vacation pay</th><th className="px-4 py-2 text-right">Hours on holiday</th>
                            <th className="px-4 py-2 text-right">Holiday pay</th><th className="px-4 py-2">Substitute day</th><th className="px-4 py-2" />
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-border">
                        {items.map((it) => {
                            const lb = it.holiday_component?.lookback ?? it.substitute_component?.lookback;
                            const pay = it.payable.find((p) => !p.already_paid_in_period);
                            return (
                                <tr key={`${it.ent_id}-${it.pays_here}`}>
                                    <td className="px-4 py-2 font-medium">{it.name}</td>
                                    <td className="px-4 py-2">{it.holiday_name}<div className="text-xs text-muted-foreground">{it.holiday_date}</div></td>
                                    <td className="px-4 py-2"><HolidayStatusBadge status={it.status} />
                                        <div className="text-xs text-muted-foreground">{it.decision.label || it.actions[0]}</div></td>
                                    <td className="px-4 py-2 text-xs tabular-nums">{lb ? `${lb.window_start} – ${lb.window_end}` : "—"}</td>
                                    <td className="px-4 py-2 text-right tabular-nums">{money(lb?.regular_wages)}</td>
                                    <td className="px-4 py-2 text-right tabular-nums">{money(lb?.vacation_pay)}</td>
                                    <td className="px-4 py-2 text-right tabular-nums">{(it.evidence.worked_minutes_on_holiday / 60).toFixed(2)}
                                        {it.decision.premium_hours && <div className="text-xs text-muted-foreground">at 1.5×</div>}</td>
                                    <td className="px-4 py-2 text-right tabular-nums font-medium">{it.external ? money(it.external.amount) : money(pay?.holiday_pay)}
                                        {pay?.formula && <div className="text-xs font-normal text-muted-foreground">{pay.formula}</div>}</td>
                                    <td className="px-4 py-2 text-xs">{it.substitute_component ? `${it.substitute_component.status_label ?? ""} ${it.substitute_component.substitute_date ?? ""}` : "—"}</td>
                                    <td className="px-4 py-2 text-right"><Button size="sm" variant="outline" onClick={() => onOpen(it.ent_id)}>Review</Button></td>
                                </tr>
                            );
                        })}
                    </tbody>
                </table>
            </div>
        </Card>
    );
}

/** The next and recent holidays for this store, so decisions are made before the holiday. */
export function UpcomingHolidaysCard({ locationId, onOpen, refreshKey }: { locationId: number; onOpen: (id: number) => void; refreshKey: number }) {
    const q = useQuery(["holidays", locationId, refreshKey], () => listHolidays(locationId));
    if (!q.data || (!q.data.holidays.length && !q.data.outstanding_substitutes.length)) return null;
    return (
        <Card>
            <CardHeader title={<span className="flex items-center gap-2"><CalendarDays className="size-4" />Public holidays: decide before the day</span>}
                        description="Ontario public holidays in the last and next 45 days. Record each employee's situation before the holiday; give substitute-day statements in advance." />
            <div className="divide-y divide-border">
                {q.data.holidays.map((h) => (
                    <div key={h.holiday_date} className="px-5 py-3">
                        <p className="text-sm font-semibold">{h.holiday_name} · {h.holiday_date}
                            <span className="ml-2 text-xs font-normal text-muted-foreground">
                                {h.summary.needs_review ? `${h.summary.needs_review} to review · ` : ""}{h.summary.ready} ready · {h.employees.length} employees
                            </span></p>
                        <div className="mt-2 flex flex-wrap gap-2">
                            {h.employees.map((e) => (
                                <button key={e.ent_id} onClick={() => onOpen(e.ent_id)} className="flex items-center gap-1 rounded-md border border-border px-2 py-1 text-xs hover:bg-muted">
                                    {e.name} <HolidayStatusBadge status={e.status} />
                                </button>
                            ))}
                        </div>
                    </div>
                ))}
                {q.data.outstanding_substitutes.length > 0 && (
                    <div className="px-5 py-3">
                        <p className="text-sm font-semibold">Substitute days still to schedule</p>
                        <div className="mt-2 flex flex-wrap gap-2">
                            {q.data.outstanding_substitutes.map((e) => (
                                <button key={e.ent_id} onClick={() => onOpen(e.ent_id)} className="rounded-md border border-warning px-2 py-1 text-xs hover:bg-muted">
                                    {e.name}: {e.holiday_name} {e.holiday_date} (by {e.substitute_component?.deadline})
                                </button>
                            ))}
                        </div>
                    </div>
                )}
            </div>
        </Card>
    );
}

const yesNo = (v: boolean | null | undefined) => (v == null ? "" : v ? "yes" : "no");
const fromYesNo = (s: string) => (s === "" ? null : s === "yes");

export function HolidayDialog({ entId, locationId, canDecide, canRecordEarnings, onClose, onChanged }: {
    entId: number | null; locationId: number; canDecide: boolean; canRecordEarnings: boolean;
    onClose: () => void; onChanged: () => void;
}) {
    const toast = useToast();
    const [ent, setEnt] = useState<HolidayEntitlement | null>(null);
    const [f, setF] = useState<HolidayFacts>({});
    const [sub, setSub] = useState({ substitute_date: "", statement_given_on: "", extension_agreement_date: "", extension_agreement_ref: "" });
    const [ext, setExt] = useState({ amount: "", reference: "" });
    const [error, setError] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);

    function load(e: HolidayEntitlement) {
        setEnt(e);
        setF(e.facts);
        setSub({ substitute_date: e.substitute_component?.substitute_date ?? "", statement_given_on: e.substitute_component?.statement_given_on ?? "",
                 extension_agreement_date: e.substitute_component?.extension_agreement_date ?? "", extension_agreement_ref: "" });
        setExt({ amount: e.external?.amount ?? "", reference: e.external?.reference ?? "" });
    }
    // The parent remounts this dialog per holiday (key), so state starts empty for each one.
    useEffect(() => {
        if (entId) getHoliday(entId).then(load).catch((e) => setError(e instanceof Error ? e.message : "Couldn't load"));
    }, [entId]);

    async function run(fn: () => Promise<HolidayEntitlement>, done: string) {
        setBusy(true);
        setError(null);
        try {
            load(await fn());
            toast.success(done);
            onChanged();
        } catch (e) {
            setError(e instanceof Error ? e.message : "Couldn't save");
        } finally {
            setBusy(false);
        }
    }
    const set = <K extends keyof HolidayFacts>(k: K, v: HolidayFacts[K]) => setF((s) => ({ ...s, [k]: v }));
    const frozen = !!(ent?.holiday_period_id || ent?.substitute_period_id);
    const ro = !canDecide || frozen;
    const ev = ent?.evidence;
    const lf = ev?.last_first_detail;
    type Comp = { title: string; lookback?: Lookback; pay_date?: string | null };
    const comps: Comp[] = [];
    if (ent?.holiday_component) comps.push({ title: "Public holiday pay", lookback: ent.holiday_component.lookback, pay_date: ent.holiday_component.pay_date });
    if (ent?.substitute_component?.lookback) comps.push({ title: ent.substitute_component.termination ? "Final-pay payout" : "Substitute day pay",
                                                           lookback: ent.substitute_component.lookback, pay_date: ent.substitute_component.pay_date });

    return (
        <Dialog open={!!entId} onOpenChange={(o) => !o && onClose()} size="lg"
                title={ent ? `${ent.name}: ${ent.holiday_name} ${ent.holiday_date}` : "Public holiday"}
                description="ProShifts supports compliance; it isn't legal advice. Unclear cases: ask your payroll professional.">
            {!ent ? <FormError message={error} /> : (
                <div className="space-y-5 text-sm">
                    <div className="flex flex-wrap items-center gap-2">
                        <HolidayStatusBadge status={ent.status} />
                        {ent.decision.path && <span className="font-medium">{ent.decision.label}</span>}
                        {ent.decision.legal_basis && <span className="text-xs text-muted-foreground">({ent.decision.legal_basis})</span>}
                        {frozen && <Badge tone="info">Frozen in an approved timesheet</Badge>}
                    </div>
                    {(ent.actions.length > 0 || ent.flags.length > 0) && (
                        <ul className="space-y-1 rounded-md border border-warning/40 bg-warning/10 p-3 text-xs">
                            {ent.actions.map((a, i) => <li key={`a${i}`}><b>To do:</b> {a}</li>)}
                            {ent.flags.map((a, i) => <li key={`f${i}`}><b>Note:</b> {a}</li>)}
                        </ul>
                    )}

                    <section>
                        <p className="mb-1 text-xs font-semibold uppercase text-muted-foreground">Evidence</p>
                        <ul className="space-y-0.5 text-xs">
                            <li>Hours worked on the holiday (shifts starting that day, store time): <b>{(ev!.worked_minutes_on_holiday / 60).toFixed(2)}</b>
                                {" "}of {(ev!.scheduled_minutes_on_holiday / 60).toFixed(2)} scheduled</li>
                            <li>Last regularly scheduled day before: {lf?.last_before ?? "none found"} {lf?.last_before_result && `(${lf.last_before_result}: ${lf.last_before_note})`}</li>
                            <li>First regularly scheduled day after: {lf?.first_after ?? "none found"} {lf?.first_after_result && `(${lf.first_after_result}: ${lf.first_after_note})`}</li>
                            <li>Worked or scheduled on the same weekday in {ev!.same_weekday_last_4_weeks} of the last 4 weeks
                                {ev!.suggested_ordinary_working_day ? " — suggests an ordinary working day (confirm below)" : ""}</li>
                        </ul>
                    </section>

                    <section className="space-y-3">
                        <p className="text-xs font-semibold uppercase text-muted-foreground">Facts you establish</p>
                        <div className="grid gap-3 sm:grid-cols-3">
                            <Field label="Ordinarily a working day?" htmlFor="h-owd"><Select id="h-owd" disabled={ro} value={yesNo(f.ordinary_working_day)} onChange={(e) => set("ordinary_working_day", fromYesNo(e.target.value))}><option value="">Not decided</option><option value="yes">Yes</option><option value="no">No</option></Select></Field>
                            <Field label="On vacation that day?" htmlFor="h-vac"><Select id="h-vac" disabled={ro} value={yesNo(f.on_vacation)} onChange={(e) => set("on_vacation", fromYesNo(e.target.value))}><option value="">Not decided</option><option value="yes">Yes</option><option value="no">No</option></Select></Field>
                            <Field label="Work on the holiday" htmlFor="h-arr"><Select id="h-arr" disabled={ro} value={f.work_arrangement ?? ""} onChange={(e) => set("work_arrangement", (e.target.value || null) as HolidayFacts["work_arrangement"])}>
                                <option value="">Not decided</option><option value="none">Not working</option><option value="required">Required (restaurant, s. 28)</option><option value="agreed">Agreed by the employee (s. 27/30)</option></Select></Field>
                        </div>
                        {f.work_arrangement === "agreed" && (
                            <div className="grid gap-3 sm:grid-cols-2">
                                <Field label="Agreement to work: date (before the holiday)" htmlFor="h-wad"><Input id="h-wad" type="date" disabled={ro} value={f.work_agreement_date ?? ""} onChange={(e) => set("work_agreement_date", e.target.value || null)} /></Field>
                                <Field label="Where the electronic or written copy is" htmlFor="h-war"><Input id="h-war" disabled={ro} value={f.work_agreement_ref ?? ""} onChange={(e) => set("work_agreement_ref", e.target.value)} /></Field>
                            </div>
                        )}
                        {(f.work_arrangement === "agreed" || f.work_arrangement === "required") && (
                            <div className="grid gap-3 sm:grid-cols-3">
                                <Field label={f.work_arrangement === "required" ? "Employer's selection (s. 28(2))" : "Compensation"} htmlFor="h-comp">
                                    <Select id="h-comp" disabled={ro} value={f.compensation ?? ""} onChange={(e) => set("compensation", (e.target.value || null) as HolidayFacts["compensation"])}>
                                        <option value="">{f.work_arrangement === "agreed" ? "Default: substitute day" : "Not selected"}</option>
                                        <option value="substitute">Regular wages + substitute day</option><option value="premium">Holiday pay + premium pay (1.5×)</option></Select></Field>
                                {f.work_arrangement === "agreed" && f.compensation === "premium" && (<>
                                    <Field label="Premium agreement date" htmlFor="h-pad"><Input id="h-pad" type="date" disabled={ro} value={f.premium_agreement_date ?? ""} onChange={(e) => set("premium_agreement_date", e.target.value || null)} /></Field>
                                    <Field label="Premium agreement reference" htmlFor="h-par"><Input id="h-par" disabled={ro} value={f.premium_agreement_ref ?? ""} onChange={(e) => set("premium_agreement_ref", e.target.value)} /></Field>
                                </>)}
                                <Field label="Holiday shift" htmlFor="h-hw"><Select id="h-hw" disabled={ro} value={f.holiday_work ?? ""} onChange={(e) => set("holiday_work", (e.target.value || null) as HolidayFacts["holiday_work"])}>
                                    <option value="">From punches</option><option value="completed">Fully worked</option><option value="reasonable_cause">Not fully worked: reasonable cause</option><option value="no_reasonable_cause">Not fully worked: no reasonable cause</option></Select></Field>
                            </div>
                        )}
                        {f.work_arrangement === "none" && f.ordinary_working_day === false && (
                            <div className="grid gap-3 sm:grid-cols-2">
                                <Field label="Agreed to holiday pay instead of a substitute day (date)" htmlFor="h-pid"><Input id="h-pid" type="date" disabled={ro} value={f.pay_instead_agreement_date ?? ""} onChange={(e) => set("pay_instead_agreement_date", e.target.value || null)} /></Field>
                                <Field label="Agreement reference" htmlFor="h-pir"><Input id="h-pir" disabled={ro} value={f.pay_instead_agreement_ref ?? ""} onChange={(e) => set("pay_instead_agreement_ref", e.target.value)} /></Field>
                            </div>
                        )}
                        <div className="grid gap-3 sm:grid-cols-2">
                            <Field label="Last-and-first rule" htmlFor="h-q" hint={ev!.last_first === "met" ? "Both days worked per punches" : "Missing punches alone never deny pay"}>
                                <Select id="h-q" disabled={ro} value={f.qualification ?? ""} onChange={(e) => set("qualification", (e.target.value || null) as HolidayFacts["qualification"])}>
                                    <option value="">{ev!.last_first === "met" ? "Met (from punches)" : "Not decided"}</option><option value="met">Met</option>
                                    <option value="reasonable_cause">Missed with reasonable cause</option><option value="failed">Failed without reasonable cause</option></Select></Field>
                            <div className="flex flex-col justify-end gap-1 text-xs">
                                <label className="flex items-center gap-2"><input type="checkbox" disabled={ro} checked={!!f.leave_or_layoff} onChange={(e) => set("leave_or_layoff", e.target.checked)} />On pregnancy/parental leave or lay-off</label>
                                <label className="flex items-center gap-2"><input type="checkbox" disabled={ro} checked={!!f.room_and_board} onChange={(e) => set("room_and_board", e.target.checked)} />Given room and board (special rules: not supported)</label>
                                <label className="flex items-center gap-2"><input type="checkbox" disabled={ro} checked={!!f.part_x_exempt} onChange={(e) => set("part_x_exempt", e.target.checked)} />Not covered by public holiday rules (exemption)</label>
                            </div>
                        </div>
                        {f.part_x_exempt && <Field label="Legal basis for the exemption" htmlFor="h-eb"><Input id="h-eb" disabled={ro} value={f.exemption_basis ?? ""} onChange={(e) => set("exemption_basis", e.target.value)} /></Field>}
                        <Field label="Note (required for attendance decisions: what happened, evidence)" htmlFor="h-note"><Textarea id="h-note" disabled={ro} value={f.note ?? ""} onChange={(e) => set("note", e.target.value)} /></Field>
                        {!ro && <div className="flex justify-end"><Button disabled={busy} onClick={() => run(() => saveHolidayDecision(ent.ent_id, f), "Decision saved")}>Save decision</Button></div>}
                    </section>

                    {comps.map((c) => c.lookback && (
                        <section key={c.title} className="rounded-md border border-border p-3">
                            <p className="mb-1 text-xs font-semibold uppercase text-muted-foreground">{c.title}{c.pay_date ? ` · paid with ${c.pay_date}` : ""}</p>
                            <p className="text-xs">Four work weeks: <b>{c.lookback.window_start} – {c.lookback.window_end}</b> · status: {c.lookback.status}</p>
                            {c.lookback.formula ? <p className="mt-1 font-medium tabular-nums">{c.lookback.formula}</p> : <p className="mt-1 text-xs text-muted-foreground">{c.lookback.note ?? "Amount not final yet."}</p>}
                            {c.lookback.sources.length > 0 && (
                                <details className="mt-1 text-xs"><summary className="cursor-pointer text-muted-foreground">Where the numbers come from ({c.lookback.sources.length})</summary>
                                    <ul className="mt-1 space-y-0.5">{c.lookback.sources.map((s, i) => (
                                        <li key={i}>{s.kind}{s.reference ? ` ${s.reference}` : ""} {s.dates ?? s.date ?? ""}{s.regular_wages ? ` · wages ${money(s.regular_wages)}` : ""}{s.vacation_pay ? ` · vacation ${money(s.vacation_pay)}` : ""}</li>))}</ul>
                                </details>
                            )}
                        </section>
                    ))}
                    {ent.premium_note && <p className="text-xs text-muted-foreground">{ent.premium_note}</p>}
                    {ent.regular_note && <p className="text-xs text-muted-foreground">{ent.regular_note}</p>}

                    {ent.decision.substitute && ent.substitute_component && (
                        <section className="space-y-3 rounded-md border border-border p-3">
                            <p className="text-xs font-semibold uppercase text-muted-foreground">Substitute day (by {ent.substitute_component.deadline})</p>
                            <div className="grid gap-3 sm:grid-cols-2">
                                <Field label="Substitute day (an ordinary working day)" htmlFor="h-sd"><Input id="h-sd" type="date" disabled={!canDecide} value={sub.substitute_date} onChange={(e) => setSub({ ...sub, substitute_date: e.target.value })} /></Field>
                                <Field label="Statement actually given on" htmlFor="h-sg" hint="Record after giving it; printing isn't delivery"><Input id="h-sg" type="date" disabled={!canDecide} value={sub.statement_given_on} onChange={(e) => setSub({ ...sub, statement_given_on: e.target.value })} /></Field>
                                <Field label="12-month extension agreement date (before the holiday)" htmlFor="h-ex"><Input id="h-ex" type="date" disabled={!canDecide} value={sub.extension_agreement_date} onChange={(e) => setSub({ ...sub, extension_agreement_date: e.target.value })} /></Field>
                                <Field label="Extension agreement reference" htmlFor="h-exr"><Input id="h-exr" disabled={!canDecide} value={sub.extension_agreement_ref} onChange={(e) => setSub({ ...sub, extension_agreement_ref: e.target.value })} /></Field>
                            </div>
                            <div className="flex flex-wrap justify-end gap-2">
                                {ent.substitute_component.substitute_date && (
                                    <a className="inline-flex items-center gap-1 rounded-md border border-border px-3 py-1.5 text-xs hover:bg-muted" href={holidayStatementUrl(ent.ent_id)} target="_blank" rel="noreferrer"><Printer className="size-3" />Printable statement</a>
                                )}
                                {canDecide && <Button size="sm" disabled={busy} onClick={() => run(() => saveHolidaySubstitute(ent.ent_id, {
                                    substitute_date: sub.substitute_date || null, statement_given_on: sub.statement_given_on || null,
                                    ...(sub.extension_agreement_date ? { extension_agreement_date: sub.extension_agreement_date, extension_agreement_ref: sub.extension_agreement_ref } : {}),
                                }), "Substitute day saved")}>Save substitute day</Button>}
                            </div>
                        </section>
                    )}

                    {canDecide && (
                        <section className="space-y-2 rounded-md border border-border p-3">
                            <p className="text-xs font-semibold uppercase text-muted-foreground">Payroll provider&rsquo;s calculation (replaces ProShifts&rsquo; amount)</p>
                            <div className="grid gap-3 sm:grid-cols-3">
                                <Field label="Amount" htmlFor="h-xa"><Input id="h-xa" inputMode="decimal" disabled={frozen} value={ext.amount} onChange={(e) => setExt({ ...ext, amount: e.target.value })} /></Field>
                                <Field label="Provider reference" htmlFor="h-xr"><Input id="h-xr" disabled={frozen} value={ext.reference} onChange={(e) => setExt({ ...ext, reference: e.target.value })} /></Field>
                                <div className="flex items-end gap-2">
                                    <Button size="sm" variant="outline" disabled={busy || frozen} onClick={() => run(() => saveHolidayExternal(ent.ent_id, ext.amount || null, ext.reference), ext.amount ? "Provider amount recorded" : "Provider amount cleared")}>Save</Button>
                                </div>
                            </div>
                        </section>
                    )}

                    <EarningsRecords locationId={locationId} userId={ent.user_id} canAdd={canRecordEarnings} onChanged={() => entId && getHoliday(entId).then(load)} />

                    {ent.history.length > 0 && (
                        <details className="text-xs"><summary className="cursor-pointer text-muted-foreground">History ({ent.history.length})</summary>
                            <ul className="mt-1 space-y-0.5">{ent.history.map((h, i) => <li key={i}>{new Date(h.at).toLocaleString()} · {h.action}{h.by ? ` by user ${h.by}` : ""}</li>)}</ul>
                        </details>
                    )}
                    <p className="flex items-center gap-1 text-xs text-muted-foreground"><ExternalLink className="size-3" />
                        <a className="underline" href="https://www.ontario.ca/document/your-guide-employment-standards-act-0/public-holidays" target="_blank" rel="noreferrer">Ontario guide: public holidays</a></p>
                    <FormError message={error} />
                </div>
            )}
        </Dialog>
    );
}

function EarningsRecords({ locationId, userId, canAdd, onChanged }: { locationId: number; userId: number; canAdd: boolean; onChanged: () => void }) {
    const [rows, setRows] = useState<EarningsRecord[] | null>(null);
    const [form, setForm] = useState({ kind: "earnings" as "earnings" | "vacation_pay", start_date: "", end_date: "", regular_wages: "", vacation_pay: "", external_reference: "" });
    const [error, setError] = useState<string | null>(null);
    const reload = () => listEarningsRecords(locationId, userId).then(setRows).catch(() => setRows([]));
    useEffect(() => { reload(); }, [locationId, userId]); // eslint-disable-line react-hooks/exhaustive-deps
    async function add() {
        setError(null);
        try {
            await addEarningsRecord(locationId, { user_id: userId, ...form, regular_wages: form.kind === "earnings" ? form.regular_wages : null });
            setForm({ ...form, start_date: "", end_date: "", regular_wages: "", vacation_pay: "", external_reference: "" });
            await reload();
            onChanged();
        } catch (e) {
            setError(e instanceof Error ? e.message : "Couldn't save");
        }
    }
    async function voidRec(id: number) {
        const reason = window.prompt("Why void this record? (kept in the record)");
        if (!reason) return;
        try {
            await voidEarningsRecord(id, reason);
            await reload();
            onChanged();
        } catch (e) {
            setError(e instanceof Error ? e.message : "Couldn't void");
        }
    }
    return (
        <section className="space-y-2 rounded-md border border-border p-3">
            <p className="text-xs font-semibold uppercase text-muted-foreground">Verified earnings ProShifts doesn&rsquo;t hold</p>
            {!rows?.length ? <p className="text-xs text-muted-foreground">None recorded.</p> : (
                <ul className="space-y-0.5 text-xs">
                    {rows.map((r) => (
                        <li key={r.record_id} className={r.voided_at ? "text-muted-foreground line-through" : ""}>
                            {r.start_date} – {r.end_date} · {r.kind === "earnings" ? `wages ${money(r.regular_wages)}, ` : ""}vacation {money(r.vacation_pay)} · {r.external_reference}
                            {!r.voided_at && canAdd && <button className="ml-2 text-danger underline" onClick={() => voidRec(r.record_id)}>void</button>}
                            {r.voided_at && ` (voided: ${r.void_reason})`}
                        </li>
                    ))}
                </ul>
            )}
            {canAdd && (
                <div className="grid gap-2 sm:grid-cols-3">
                    <Select aria-label="Kind" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value as "earnings" | "vacation_pay" })}>
                        <option value="earnings">Wages + vacation (pre-ProShifts)</option><option value="vacation_pay">Vacation pay only</option></Select>
                    <Input aria-label="From" type="date" value={form.start_date} onChange={(e) => setForm({ ...form, start_date: e.target.value })} />
                    <Input aria-label="To" type="date" value={form.end_date} onChange={(e) => setForm({ ...form, end_date: e.target.value })} />
                    <Input aria-label="Regular wages" placeholder="Regular wages" disabled={form.kind !== "earnings"} value={form.regular_wages} onChange={(e) => setForm({ ...form, regular_wages: e.target.value })} />
                    <Input aria-label="Vacation pay" placeholder="Vacation pay" value={form.vacation_pay} onChange={(e) => setForm({ ...form, vacation_pay: e.target.value })} />
                    <Input aria-label="Payroll reference" placeholder="Payroll reference" value={form.external_reference} onChange={(e) => setForm({ ...form, external_reference: e.target.value })} />
                    <div className="sm:col-span-3 flex justify-end"><Button size="sm" variant="outline" onClick={add}>Add verified record</Button></div>
                </div>
            )}
            <FormError message={error} />
        </section>
    );
}
