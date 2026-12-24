"use client";

import { useState } from "react";
import { Scale } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Field, FormError, Input, Select } from "@/components/ui/form";
import { Card, CardHeader, ErrorState, Skeleton } from "@/components/ui/primitives";
import { useToast } from "@/components/ui/toast";
import { getLaborPolicy, saveLaborPolicy, type LaborPolicy } from "@/lib/api/compliance";
import { useQuery } from "@/lib/hooks/use-query";

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

/** Store labor rules: jurisdiction, work week, attendance windows, auto punch-out, rounding, pay periods. */
export function LaborRulesCard({ locationId, readOnly }: { locationId: number; readOnly: boolean }) {
    const policy = useQuery(["labor-policy", locationId], () => getLaborPolicy(locationId));
    return (
        <Card>
            <CardHeader title={<span className="flex items-center gap-2"><Scale className="size-4" />Labor rules and attendance</span>}
                        description="Ontario (Employment Standards Act, 2000). These settings decide clock-in windows, alerts and pay periods for this store." />
            {policy.error ? <ErrorState message={policy.error.message} onRetry={policy.refetch} /> :
                !policy.data ? <Skeleton className="m-5 h-48" /> :
                    <Form key={JSON.stringify(policy.data)} initial={policy.data} readOnly={readOnly} onSaved={(p) => policy.setData(p)} locationId={locationId} />}
        </Card>
    );
}

function Form({ initial, readOnly, onSaved, locationId }: { initial: LaborPolicy; readOnly: boolean; locationId: number; onSaved: (p: LaborPolicy) => void }) {
    const toast = useToast();
    const [p, setP] = useState(initial);
    const [a, setA] = useState(initial.attendance);
    const [error, setError] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const num = (k: keyof typeof a, label: string, hint?: string) => (
        <Field label={label} htmlFor={`lr-${k}`} hint={hint}>
            <Input id={`lr-${k}`} type="number" min={0} value={a[k] ?? ""} disabled={readOnly}
                   onChange={(e) => setA({ ...a, [k]: e.target.value === "" ? null : Number(e.target.value) })} />
        </Field>
    );
    async function save() {
        setBusy(true);
        setError(null);
        try {
            const saved = await saveLaborPolicy(locationId, {
                week_start_day: p.week_start_day, regular_workday_hours: p.regular_workday_hours, workplace_type: p.workplace_type,
                pay_frequency: p.pay_frequency, pay_period_anchor: p.pay_period_anchor,
                holiday_history_start: p.holiday_history_start, ...a,
            });
            onSaved(saved);
            toast.success("Labor rules saved");
        } catch (e) {
            setError(e instanceof Error ? e.message : "Couldn't save");
        } finally {
            setBusy(false);
        }
    }
    return (
        <div className="space-y-4 p-5 pt-0">
            <div className="grid gap-3 sm:grid-cols-3">
                <Field label="Work week starts" htmlFor="lr-week">
                    <Select id="lr-week" value={p.week_start_day} disabled={readOnly} onChange={(e) => setP({ ...p, week_start_day: Number(e.target.value) })}>
                        {DAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
                    </Select>
                </Field>
                <Field label="Regular workday (hours)" htmlFor="lr-day" hint="Only if longer than 8">
                    <Input id="lr-day" type="number" min={8} max={24} step={0.5} value={p.regular_workday_hours ?? ""} disabled={readOnly}
                           onChange={(e) => setP({ ...p, regular_workday_hours: e.target.value ? Number(e.target.value) : null })} />
                </Field>
                <Field label="Workplace type" htmlFor="lr-type" hint="Sets the minimum working age">
                    <Select id="lr-type" value={p.workplace_type} disabled={readOnly} onChange={(e) => setP({ ...p, workplace_type: e.target.value as LaborPolicy["workplace_type"] })}>
                        <option value="other">Store, office or dining room (14+)</option>
                        <option value="factory">Factory or kitchen (15+)</option>
                        <option value="logging">Logging (16+)</option>
                    </Select>
                </Field>
            </div>
            <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Attendance (minutes)</p>
            <div className="grid gap-3 sm:grid-cols-3">
                {num("early_clock_in_minutes", "Clock in early by", "Before the shift starts")}
                {num("late_clock_in_minutes", "Clock in late up to", "After that, a manager clocks them in")}
                {num("late_grace_minutes", "Late grace", "Later than this is flagged late")}
                {num("early_clock_out_minutes", "Clock out early by")}
                {num("late_clock_out_minutes", "Clock out late up to")}
                {num("missed_clock_in_minutes", "Alert if not in after")}
                {num("auto_punch_out_minutes", "Auto punch-out after shift end", "Empty = off. Flagged for review")}
                {num("break_reminder_minutes", "Eating period reminder", "Minutes before 5 hours")}
                <Field label="Round punches for pay" htmlFor="lr-round" hint="Actual punches are always kept">
                    <Select id="lr-round" value={a.rounding_minutes} disabled={readOnly} onChange={(e) => setA({ ...a, rounding_minutes: Number(e.target.value) })}>
                        {[0, 5, 6, 10, 15].map((m) => <option key={m} value={m}>{m ? `Nearest ${m} minutes` : "Off"}</option>)}
                    </Select>
                </Field>
            </div>
            {a.rounding_minutes > 0 && <p className="rounded-md bg-warning/10 px-3 py-2 text-xs">{initial.rounding_note ?? "Ontario requires paying for all hours worked; rounding must not reduce pay over time."}</p>}
            <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Pay periods</p>
            <div className="grid gap-3 sm:grid-cols-3">
                <Field label="Frequency" htmlFor="lr-freq">
                    <Select id="lr-freq" value={p.pay_frequency} disabled={readOnly} onChange={(e) => setP({ ...p, pay_frequency: e.target.value as LaborPolicy["pay_frequency"] })}>
                        <option value="weekly">Weekly</option>
                        <option value="biweekly">Every two weeks</option>
                    </Select>
                </Field>
                <Field label="A period starts on" htmlFor="lr-anchor" hint="Any first day of a period">
                    <Input id="lr-anchor" type="date" value={p.pay_period_anchor ?? ""} disabled={readOnly} onChange={(e) => setP({ ...p, pay_period_anchor: e.target.value || null })} />
                </Field>
                <Field label="ProShifts holds complete pay records from" htmlFor="lr-history"
                       hint="Public holiday pay looks back 4 weeks; earlier dates need verified records from your payroll provider">
                    <Input id="lr-history" type="date" value={p.holiday_history_start ?? ""} disabled={readOnly} onChange={(e) => setP({ ...p, holiday_history_start: e.target.value || null })} />
                </Field>
            </div>
            <FormError message={error} />
            {!readOnly && <div className="flex justify-end"><Button onClick={save} disabled={busy}>{busy ? "Saving…" : "Save labor rules"}</Button></div>}
        </div>
    );
}
