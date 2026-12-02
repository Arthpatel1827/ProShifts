"use client";

// Publish now or later, and the store's auto-schedule. Times are the store's clock
// (the server reads "YYYY-MM-DDTHH:MM" in the location's time zone).
import { useEffect, useState } from "react";
import { Clock, Repeat, Send } from "lucide-react";
import { Dialog } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Field, FormError, Input } from "@/components/ui/form";
import { useToast } from "@/components/ui/toast";
import {
    getAutoSchedule, publishWeek, saveAutoSchedule, schedulePublish, type AutoScheduleSettings,
} from "@/lib/api/shifts";
import { addDaysToKey, formatKey, todayKey } from "@/lib/format";
import { cn } from "@/lib/utils";

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const errMsg = (e: unknown) => (e instanceof Error ? e.message : undefined);

type PublishProps = {
    open: boolean;
    onOpenChange: (open: boolean) => void;
    locationId: number;
    locationName: string;
    weekKey: string;
    weekLabel: string;
    draftCount: number;
    openCount: number;
    tz: string;
    /** When this week already has a scheduled publish. */
    pendingLabel?: string | null;
    onDone: () => void;
};

// Remounted on open/close so every opening starts from fresh values.
export function PublishDialog(props: PublishProps) {
    return <PublishDialogBody key={props.open ? "open" : "closed"} {...props} />;
}

function PublishDialogBody({
    open, onOpenChange, locationId, locationName, weekKey, weekLabel, draftCount, openCount, tz, pendingLabel, onDone,
}: PublishProps) {
    const toast = useToast();
    const [mode, setMode] = useState<"now" | "later">(pendingLabel ? "later" : "now");
    const [day, setDay] = useState(() => addDaysToKey(todayKey(tz), 1));
    const [time, setTime] = useState("17:00");
    const [pending, setPending] = useState(false);
    const [error, setError] = useState<string | null>(null);

    async function submit() {
        setPending(true);
        setError(null);
        try {
            if (mode === "now") {
                const count = await publishWeek(locationId, weekKey);
                toast.success(`Published ${count} shift${count === 1 ? "" : "s"}`, "Your team has been notified.");
            } else {
                const res = await schedulePublish(locationId, weekKey, `${day}T${time}`);
                toast.success("Publish scheduled", `${weekLabel} publishes by itself ${res.publish_at_label}.`);
            }
            onOpenChange(false);
            onDone();
        } catch (e) {
            setError(errMsg(e) ?? "Something went wrong");
        } finally {
            setPending(false);
        }
    }

    const unassigned = openCount ? ` ${openCount} shift${openCount === 1 ? " is" : "s are"} still unassigned.` : "";
    return (
        <Dialog
            open={open}
            onOpenChange={onOpenChange}
            title="Publish this week"
            description={`${draftCount} draft shift${draftCount === 1 ? "" : "s"} for ${weekLabel} at ${locationName}.${unassigned}`}
            footer={
                <>
                    <Button variant="ghost" onClick={() => onOpenChange(false)} disabled={pending}>Cancel</Button>
                    <Button onClick={submit} disabled={pending || (mode === "later" && (!day || !time))}>
                        {pending ? "Working…" : mode === "now" ? <><Send /> Publish now</> : <><Clock /> Schedule publish</>}
                    </Button>
                </>
            }
        >
            <div className="space-y-4">
                <div role="radiogroup" aria-label="When" className="grid grid-cols-2 gap-2">
                    {([["now", "Publish now", "Staff are notified right away."],
                        ["later", "Publish later", "Pick a day and time; it publishes by itself."]] as const).map(([id, label, hint]) => (
                        <button
                            key={id}
                            role="radio"
                            aria-checked={mode === id}
                            onClick={() => setMode(id)}
                            className={cn(
                                "rounded-lg border p-3 text-left transition-colors",
                                mode === id ? "border-primary bg-primary/5 ring-1 ring-primary" : "border-border hover:bg-muted"
                            )}
                        >
                            <p className="text-sm font-semibold">{label}</p>
                            <p className="mt-0.5 text-xs text-muted-foreground">{hint}</p>
                        </button>
                    ))}
                </div>
                {mode === "later" && (
                    <div className="space-y-3">
                        {pendingLabel && (
                            <p className="rounded-md bg-muted px-3 py-2 text-xs text-muted-foreground">
                                Currently set for {pendingLabel}. Saving moves it to the new time.
                            </p>
                        )}
                        <div className="grid grid-cols-2 gap-3">
                            <Field label="Day" htmlFor="publish-day">
                                <Input id="publish-day" type="date" value={day} min={todayKey(tz)} onChange={(e) => setDay(e.target.value)} />
                            </Field>
                            <Field label="Time" htmlFor="publish-time" hint={`Store time (${tz})`}>
                                <Input id="publish-time" type="time" step={300} value={time} onChange={(e) => setTime(e.target.value)} />
                            </Field>
                        </div>
                        <p className="text-xs text-muted-foreground">
                            Drafts you add to this week before then are published too. Staff are notified at that time.
                        </p>
                    </div>
                )}
                <FormError message={error} />
            </div>
        </Dialog>
    );
}

type AutoProps = {
    open: boolean;
    onOpenChange: (open: boolean) => void;
    locationId: number;
    locationName: string;
    onSaved: (s: AutoScheduleSettings) => void;
};

export function AutoScheduleDialog(props: AutoProps) {
    return <AutoScheduleDialogBody key={props.open ? `open-${props.locationId}` : "closed"} {...props} />;
}

function AutoScheduleDialogBody({ open, onOpenChange, locationId, locationName, onSaved }: AutoProps) {
    const toast = useToast();
    const [settings, setSettings] = useState<AutoScheduleSettings | null>(null);
    const [enabled, setEnabled] = useState(false);
    const [weekday, setWeekday] = useState(3);
    const [time, setTime] = useState("17:00");
    const [pending, setPending] = useState(false);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        if (!open) return;
        getAutoSchedule(locationId)
            .then((s) => { setSettings(s); setEnabled(s.enabled); setWeekday(s.weekday); setTime(s.time); })
            .catch((e) => setError(errMsg(e) ?? "Couldn't load auto-schedule"));
    }, [open, locationId]);

    async function save() {
        setPending(true);
        setError(null);
        try {
            const s = await saveAutoSchedule({ location_id: locationId, enabled, weekday, time });
            setSettings(s);
            onSaved(s);
            toast.success(s.enabled ? "Auto-schedule on" : "Auto-schedule off",
                s.enabled && s.next_run_label ? `Next: ${s.next_run_label}.` : undefined);
            onOpenChange(false);
        } catch (e) {
            setError(errMsg(e) ?? "Couldn't save");
        } finally {
            setPending(false);
        }
    }

    const last = settings?.last_run;
    return (
        <Dialog
            open={open}
            onOpenChange={onOpenChange}
            title={`Auto-schedule · ${locationName}`}
            description="Publish next week's schedule automatically, with nobody having to press Publish."
            footer={
                <>
                    <Button variant="ghost" onClick={() => onOpenChange(false)} disabled={pending}>Cancel</Button>
                    <Button onClick={save} disabled={pending || !settings}>{pending ? "Saving…" : "Save"}</Button>
                </>
            }
        >
            {!settings && !error ? (
                <p className="text-sm text-muted-foreground">Loading…</p>
            ) : (
                <div className="space-y-4">
                    <label className="flex cursor-pointer items-start gap-3 rounded-lg border border-border p-3">
                        <input type="checkbox" className="mt-1 size-4 accent-[var(--color-primary)]" checked={enabled}
                               onChange={(e) => setEnabled(e.target.checked)} />
                        <span>
                            <span className="block text-sm font-semibold">Publish next week automatically</span>
                            <span className="block text-xs text-muted-foreground">Only for {locationName}. Off until you turn it on.</span>
                        </span>
                    </label>

                    <ul className="space-y-1 rounded-lg bg-muted/60 p-3 text-xs text-foreground">
                        <li>• Next week has no shifts → this week is copied with the same people.</li>
                        <li>• Anyone who can&apos;t work (time off, availability, another shift) is left off; that shift stays open.</li>
                        <li>• Next week already has shifts → those are published as they are.</li>
                        <li>• Staff get the usual “Schedule published” notice; managers get a summary.</li>
                    </ul>

                    <fieldset disabled={!enabled} className={cn("space-y-3", !enabled && "opacity-50")}>
                        <div className="space-y-1.5">
                            <p className="text-sm font-medium">Every</p>
                            <div className="grid grid-cols-7 gap-1" role="radiogroup" aria-label="Weekday">
                                {WEEKDAYS.map((w, i) => (
                                    <button key={w} type="button" role="radio" aria-checked={weekday === i} onClick={() => setWeekday(i)}
                                            className={cn("rounded-md border py-1.5 text-xs font-semibold",
                                                weekday === i ? "border-primary bg-primary text-primary-foreground" : "border-border hover:bg-muted")}>
                                        {w}
                                    </button>
                                ))}
                            </div>
                        </div>
                        <Field label="At" htmlFor="auto-time" hint={`Store time (${settings?.timezone ?? ""})`}>
                            <Input id="auto-time" type="time" step={300} value={time} onChange={(e) => setTime(e.target.value)} className="max-w-40" />
                        </Field>
                    </fieldset>

                    {settings?.enabled && settings.next_run_label && (
                        <p className="flex items-center gap-1.5 text-sm font-medium text-primary">
                            <Repeat className="size-4" /> Next: {settings.next_run_label} publishes the week of {formatKey(settings.next_week_start!, { weekday: undefined, month: "short", day: "numeric", year: undefined })}.
                        </p>
                    )}
                    {last && (
                        <p className="text-xs text-muted-foreground">
                            Last run {last.publish_at_label}:{" "}
                            {last.status === "done" ? `${last.result?.published ?? 0} shifts published` : last.result?.reason ?? "nothing published"}
                            {last.result?.left_off?.length ? `, ${last.result.left_off.length} left off` : ""}.
                        </p>
                    )}
                    <FormError message={error} />
                </div>
            )}
        </Dialog>
    );
}
