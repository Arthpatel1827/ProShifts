"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
    ChevronRight, Coffee, Delete, KeyRound, Loader2, Lock, LogIn, LogOut, Play, Smile, CheckCircle2, XCircle,
} from "lucide-react";
import { cn } from "@/lib/utils";

type Session = { device: string; location: string | null; company: string | null; timezone: string };
type Action = "clock_in" | "break_start" | "break_end" | "clock_out";
type Person = {
    user_id: number; name: string; role: string | null; start: string; end: string;
    status: "not_started" | "working" | "on_break"; since: string | null; options: Action[];
    has_pin?: boolean;
    break?: { status: "overdue" | "due_soon" | "later" | "on_break"; due_at: string; minutes?: number | null } | null;
};

/** The break tag on a person's row (same suggestion as the manager's "Breaks next"). */
function breakTag(p: Person): { text: string; cls: string } | null {
    const b = p.break;
    if (!b) return null;
    if (b.status === "overdue") return { text: "Break overdue", cls: "bg-destructive/10 text-destructive" };
    if (b.status === "due_soon") return { text: b.minutes && b.minutes > 0 ? `Break in ${b.minutes} min` : "Break now", cls: "bg-warning/15 text-warning" };
    if (b.status === "on_break") return { text: `Back by ${b.due_at}`, cls: "bg-muted text-muted-foreground" };
    return { text: `Break by ${b.due_at}`, cls: "bg-muted text-muted-foreground" };
}
type Screen =
    | { kind: "list" }
    | { kind: "actions"; person: Person }
    | { kind: "pin"; person: Person; action: Action; error?: string }
    | { kind: "done"; tone: "success" | "break" | "back" | "bye"; title: string; lines: string[] }
    | { kind: "error"; message: string; locked?: boolean };

const ACTION = {
    clock_in: { label: "Clock in", sub: "Start your shift", Icon: LogIn, verb: "Clock in" },
    break_start: { label: "Start break", sub: "Pause the clock", Icon: Coffee, verb: "Start break" },
    break_end: { label: "End break", sub: "Back to work", Icon: Play, verb: "End break" },
    clock_out: { label: "Clock out", sub: "End your shift", Icon: LogOut, verb: "Clock out" },
} satisfies Record<Action, { label: string; sub: string; Icon: typeof LogIn; verb: string }>;

const STATUS = {
    not_started: (p: Person) => ({ text: `Starts ${p.start}`, cls: "bg-muted text-muted-foreground" }),
    working: (p: Person) => ({ text: p.since ? `Working since ${p.since}` : "Working", cls: "bg-success/15 text-success" }),
    on_break: (p: Person) => ({ text: p.since ? `On break since ${p.since}` : "On break", cls: "bg-warning/15 text-warning" }),
};

const DIGITS = ["1", "2", "3", "4", "5", "6", "7", "8", "9"];
const IDLE_MS = 30_000;          // back to the list after 30 s without a tap
const DONE_MS = 5_000;
const ERROR_MS = 4_500;
const REFRESH_MS = 30_000;

const hm = (mins: number | null | undefined) =>
    mins == null ? "" : mins < 1 ? "under a minute" : mins >= 60 ? `${Math.floor(mins / 60)}h ${mins % 60}m` : `${mins} min`;

/**
 * ProShifts Punch In: the shared tablet at the store.
 * 1. Everyone working here today, whoever starts closest to now first.
 * 2. Tap your name: only the actions that fit where you are in your shift.
 * 3. Your PIN confirms it's you. 4. A short message, then back to the list.
 * Only first name + last initial, role and shift times are shown. The PIN never leaves
 * this screen except in the punch request, and is cleared right after.
 */
export default function KioskScreen() {
    const [session, setSession] = useState<Session | null>(null);
    const [setupError, setSetupError] = useState<string | null>(null);
    const [code, setCode] = useState("");
    const [codeError, setCodeError] = useState<string | null>(null);
    const [codeBusy, setCodeBusy] = useState(false);

    const redeem = async (e: React.FormEvent) => {
        e.preventDefault();
        setCodeError(null);
        if (code.replace(/[^A-Za-z0-9]/g, "").length !== 8) return setCodeError("Enter the 8-character code.");
        setCodeBusy(true);
        try {
            const r = await fetch("/api/kiosk/setup", {
                method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code }),
            });
            const body = await r.json().catch(() => ({}));
            if (!r.ok) {
                setCodeError(r.status === 429 ? "Too many tries. Wait a minute and try again." : body.error ?? "That code isn't valid.");
                return;
            }
            window.location.replace("/kiosk");
        } catch {
            setCodeError("Can't reach ProShifts right now.");
        } finally {
            setCodeBusy(false);
        }
    };
    const [people, setPeople] = useState<Person[] | null>(null);
    const [listError, setListError] = useState(false);
    const [screen, setScreen] = useState<Screen>({ kind: "list" });
    const [pin, setPin] = useState("");
    const [busy, setBusy] = useState(false);
    const [now, setNow] = useState<Date | null>(null);
    const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
    // Digits typed so far, readable synchronously so a fast fourth tap can't send twice.
    const pinRef = useRef("");
    const sending = useRef(false);

    const loadToday = useCallback(async () => {
        try {
            const r = await fetch("/api/kiosk/today", { cache: "no-store" });
            if (!r.ok) throw new Error();
            setPeople((await r.json()).people ?? []);
            setListError(false);
        } catch {
            setListError(true);
        }
    }, []);

    useEffect(() => {
        fetch("/api/kiosk/session", { cache: "no-store" })
            .then(async (r) => (r.ok ? setSession(await r.json()) : setSetupError((await r.json().catch(() => ({}))).error ?? "This tablet isn't set up.")))
            .catch(() => setSetupError("Can't reach ProShifts right now."));
        const first = setTimeout(() => { setNow(new Date()); void loadToday(); }, 0);
        const clock = setInterval(() => setNow(new Date()), 15_000);
        const list = setInterval(() => void loadToday(), REFRESH_MS);
        return () => { clearTimeout(first); clearInterval(clock); clearInterval(list); };
    }, [loadToday]);

    const go = useCallback((next: Screen, ms?: number) => {
        clearTimeout(timer.current);
        pinRef.current = "";
        setPin("");
        setScreen(next);
        if (next.kind !== "list") {
            timer.current = setTimeout(() => { setScreen({ kind: "list" }); setPin(""); }, ms ?? IDLE_MS);
        }
    }, []);
    const home = useCallback(() => go({ kind: "list" }), [go]);
    // A tap on the keypad only restarts the idle timer (keeps the digits typed so far).
    const touch = useCallback(() => {
        clearTimeout(timer.current);
        timer.current = setTimeout(() => { setScreen({ kind: "list" }); setPin(""); }, IDLE_MS);
    }, []);

    const send = useCallback(async (person: Person, action: Action, code: string) => {
        setBusy(true);
        try {
            const res = await fetch("/api/kiosk/punch", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                // No PIN yet: the code typed is a manager's, approving this punch.
                body: JSON.stringify(person.has_pin === false
                    ? { user_id: person.user_id, action, manager_pin: code }
                    : { user_id: person.user_id, action, pin: code }),
            });
            const body = await res.json().catch(() => ({}));
            if (res.status === 429) return go({ kind: "error", message: "Too many tries. Wait a minute and try again." }, ERROR_MS);
            if (res.status === 423) return go({ kind: "error", message: body.error ?? "Locked for a few minutes.", locked: true }, ERROR_MS);
            if (!res.ok && body.code === "INVALID_PIN") {
                return go({ kind: "pin", person, action, error: person.has_pin === false
                    ? "That isn't a manager's PIN for this store. Try again."
                    : "That PIN didn't match. Try again." });
            }
            if (!res.ok) return go({ kind: "error", message: body.error ?? "Something went wrong." }, ERROR_MS);

            const first = body.first_name ?? person.name.split(" ")[0];
            const approved = body.approved_by
                ? [`Approved by ${body.approved_by}`, "Set your PIN in the ProShifts app before your next punch."]
                : [];
            const shift = body.shift ? `${body.shift.role ?? person.role ?? "Shift"} until ${body.shift.end}` : null;
            switch (body.status) {
                case "clocked_in":
                    go({ kind: "done", tone: "success", title: `You're clocked in, ${first}`,
                         lines: [body.time, shift, ...(approved.length ? approved : ["Have a good shift."])].filter(Boolean) as string[] }, DONE_MS);
                    break;
                case "break_started":
                    go({ kind: "done", tone: "break", title: `Enjoy your break, ${first}`,
                         lines: [`Started ${body.time}${body.break_minutes ? ` · ${body.break_minutes} min break` : ""}`,
                                 "Tap your name and End break when you're back.", ...approved] }, DONE_MS);
                    break;
                case "break_ended":
                    go({ kind: "done", tone: "back", title: `Welcome back, ${first}`,
                         lines: [body.break_length != null ? `Break was ${hm(body.break_length)}` : "", "You're back on the clock.", ...approved].filter(Boolean) }, DONE_MS);
                    break;
                case "clocked_out":
                    go({ kind: "done", tone: "bye", title: `Thanks, ${first}. See you next time`,
                         lines: [`Clocked out ${body.time}${body.worked_minutes != null ? ` · ${hm(body.worked_minutes)} worked` : ""}`, ...approved] }, DONE_MS);
                    break;
                default:
                    go({ kind: "error", message: "Something went wrong." }, ERROR_MS);
            }
            void loadToday();
        } catch {
            go({ kind: "error", message: "Can't reach ProShifts. Check the tablet's connection." }, ERROR_MS);
        } finally {
            setBusy(false);
        }
    }, [go, loadToday]);

    const press = useCallback((d: string) => {
        if (busy || sending.current || screen.kind !== "pin") return;
        const { person, action } = screen;
        touch();
        if (screen.error) setScreen({ kind: "pin", person, action });
        const next = (pinRef.current + d).slice(0, 4);
        pinRef.current = next;
        setPin(next);
        if (next.length === 4) {
            sending.current = true;
            void send(person, action, next).finally(() => { sending.current = false; pinRef.current = ""; });
        }
    }, [busy, screen, touch, send]);

    useEffect(() => {
        function onKey(e: KeyboardEvent) {
            if (/^\d$/.test(e.key)) press(e.key);
            else if (e.key === "Backspace") { pinRef.current = pinRef.current.slice(0, -1); setPin(pinRef.current); }
            else if (e.key === "Escape") home();
        }
        window.addEventListener("keydown", onKey);
        return () => window.removeEventListener("keydown", onKey);
    }, [press, home]);

    const tz = session?.timezone;
    const time = now && session ? now.toLocaleTimeString("en-CA", { hour: "numeric", minute: "2-digit", hour12: true, timeZone: tz }) : "";
    const date = now && session ? now.toLocaleDateString("en-CA", { weekday: "long", month: "short", day: "numeric", timeZone: tz }) : "";

    if (setupError) {
        // Not set up yet: a manager types a one-time code from their own phone or computer,
        // so nobody ever signs in on the shared tablet.
        return (
            <main className="flex min-h-dvh flex-col items-center justify-center gap-4 bg-background p-6 text-center">
                <Lock className="size-10 text-muted-foreground" />
                <h1 className="text-2xl font-semibold">Set up this tablet</h1>
                <p className="max-w-md text-muted-foreground">
                    Managers: in ProShifts on your own phone or computer, go to Settings → Punch-in tablets and
                    tap <b>Get setup code</b>. Then type the code here. Nobody signs in on this tablet.
                </p>
                <form onSubmit={redeem} className="mt-2 flex w-full max-w-sm flex-col items-center gap-3">
                    <input
                        value={code}
                        onChange={(e) => { setCode(e.target.value.toUpperCase().slice(0, 9)); setCodeError(null); }}
                        placeholder="ABCD-EFGH"
                        aria-label="Setup code"
                        autoCapitalize="characters"
                        autoComplete="off"
                        spellCheck={false}
                        className="h-16 w-full rounded-2xl border border-border bg-card text-center font-mono text-3xl tracking-[0.25em] outline-none focus:border-primary"
                    />
                    {codeError && <p role="alert" className="text-sm font-medium text-destructive">{codeError}</p>}
                    <button type="submit" disabled={codeBusy}
                        className="h-14 w-full rounded-2xl bg-primary text-lg font-semibold text-primary-foreground disabled:opacity-60">
                        {codeBusy ? "Setting up…" : "Set up tablet"}
                    </button>
                </form>
            </main>
        );
    }

    return (
        <main className="flex min-h-dvh flex-col items-center bg-background px-4 py-6 select-none">
            <header className="text-center">
                <p className="text-sm font-semibold uppercase tracking-[0.2em] text-primary">ProShifts</p>
                <h1 className="mt-1 text-3xl font-bold text-foreground">
                    {screen.kind === "list" ? "Who's clocking?" : "Clock in or out"}
                </h1>
                <p className="mt-1 text-sm text-muted-foreground" aria-live="polite">
                    {session ? [session.location, date, time].filter(Boolean).join(" · ") : "Loading…"}
                </p>
            </header>

            <section className="mt-6 flex w-full max-w-xl flex-1 flex-col" aria-live="assertive">
                {screen.kind === "list" && (
                    <>
                        <p className="mb-3 text-center text-base text-muted-foreground">Tap your name to start.</p>
                        {(() => {
                            const due = (people ?? []).filter((p) => p.break && (p.break.status === "overdue" || p.break.status === "due_soon"));
                            if (!due.length) return null;
                            return (
                                <p className="mb-3 flex flex-wrap items-center justify-center gap-x-2 gap-y-1 rounded-xl bg-warning/10 px-4 py-2 text-sm text-foreground" data-testid="kiosk-breaks-next">
                                    <Coffee className="size-4 text-warning" aria-hidden />
                                    <span className="font-semibold">Breaks next:</span>
                                    {due.map((p, i) => (
                                        <span key={p.user_id}>
                                            {p.name} ({p.break!.status === "overdue" ? "overdue" : breakTag(p)!.text.replace("Break ", "")}){i < due.length - 1 ? "," : ""}
                                        </span>
                                    ))}
                                </p>
                            );
                        })()}
                        {people === null ? (
                            <Loader2 className="mx-auto mt-10 size-7 animate-spin text-primary" aria-label="Loading" />
                        ) : people.length === 0 ? (
                            <p className="mt-10 text-center text-lg text-muted-foreground">
                                {listError ? "Can't reach ProShifts right now. Check the tablet's connection." : "Nobody else is scheduled here today."}
                            </p>
                        ) : (
                            <ul className="space-y-2" data-testid="kiosk-people">
                                {people.map((p) => {
                                    const st = STATUS[p.status](p);
                                    return (
                                        <li key={p.user_id}>
                                            <button type="button" onClick={() => go({ kind: "actions", person: p })}
                                                className="flex w-full items-center gap-4 rounded-2xl border border-border bg-card px-4 py-3 text-left shadow-sm transition-transform active:scale-[0.99] active:bg-primary/5">
                                                <span className="flex size-12 shrink-0 items-center justify-center rounded-full bg-primary/10 text-lg font-semibold text-primary">
                                                    {p.name.split(" ").map((w) => w[0]).join("").slice(0, 2)}
                                                </span>
                                                <span className="min-w-0 flex-1">
                                                    <span className="flex items-center gap-2">
                                                        <span className="truncate text-lg font-semibold text-foreground">{p.name}</span>
                                                        {p.has_pin === false && (
                                                            <span className="shrink-0 rounded-full bg-warning/15 px-2 py-0.5 text-xs font-medium text-warning">No PIN</span>
                                                        )}
                                                    </span>
                                                    <span className="block truncate text-sm text-muted-foreground">
                                                        {p.role ? `${p.role} · ` : ""}{p.start} – {p.end}
                                                    </span>
                                                    {breakTag(p) && (
                                                        <span className={cn("mt-1 inline-block rounded-full px-2 py-0.5 text-xs font-medium", breakTag(p)!.cls)}>
                                                            {breakTag(p)!.text}
                                                        </span>
                                                    )}
                                                </span>
                                                <span className={cn("shrink-0 rounded-full px-3 py-1 text-sm font-medium", st.cls)}>{st.text}</span>
                                                <ChevronRight className="size-5 shrink-0 text-muted-foreground" aria-hidden />
                                            </button>
                                        </li>
                                    );
                                })}
                            </ul>
                        )}
                        <p className="mt-5 text-center text-sm text-muted-foreground">
                            Not on the list? You&apos;re not scheduled here today. Ask your manager.
                        </p>
                    </>
                )}

                {screen.kind === "actions" && (
                    <div className="mx-auto w-full max-w-md text-center">
                        <h2 className="text-3xl font-bold">{screen.person.name}</h2>
                        <p className="mt-1 text-muted-foreground">{STATUS[screen.person.status](screen.person).text}</p>
                        {screen.person.has_pin === false && (
                            <p className="mt-3 rounded-xl bg-warning/10 px-4 py-2 text-sm text-foreground">
                                No PIN created yet. A manager will need to approve this punch.
                            </p>
                        )}
                        <div className="mt-6 grid gap-3">
                            {screen.person.options.map((a, i) => {
                                const { label, sub, Icon } = ACTION[a];
                                return (
                                    <button key={a} type="button" onClick={() => go({ kind: "pin", person: screen.person, action: a })}
                                        className={cn("flex h-24 items-center justify-center gap-4 rounded-2xl text-xl font-semibold shadow-sm transition-transform active:scale-[0.98]",
                                            i === 0 ? "bg-primary text-primary-foreground" : "border-2 border-border bg-card text-foreground")}>
                                        <Icon className="size-8" aria-hidden />
                                        <span className="text-left">{label}<span className={cn("block text-sm font-normal", i === 0 ? "text-primary-foreground/80" : "text-muted-foreground")}>{sub}</span></span>
                                    </button>
                                );
                            })}
                        </div>
                        <button type="button" onClick={home} className="mt-6 text-base text-muted-foreground underline">Not you? Back to the list</button>
                    </div>
                )}

                {screen.kind === "pin" && (
                    <div className="mx-auto flex w-full max-w-sm flex-col items-center">
                        {screen.person.has_pin === false ? (
                            <>
                                <span className="flex size-12 items-center justify-center rounded-full bg-warning/15 text-warning">
                                    <KeyRound className="size-6" aria-hidden />
                                </span>
                                <p className="mt-2 text-xl font-semibold text-foreground">{screen.person.name.split(" ")[0]} hasn&apos;t created a PIN</p>
                                <p className="mt-1 text-center text-sm text-muted-foreground">
                                    Manager override needed. A manager or supervisor enters their own PIN.
                                </p>
                                <p className="mt-3 rounded-full bg-primary/10 px-4 py-1.5 text-sm font-medium text-primary">
                                    {ACTION[screen.action].verb} {screen.person.name} · manager PIN
                                </p>
                            </>
                        ) : (
                            <p className="rounded-full bg-primary/10 px-4 py-1.5 text-sm font-medium text-primary">
                                {ACTION[screen.action].verb} as {screen.person.name}
                            </p>
                        )}
                        <p className="mt-4 text-lg font-medium text-foreground">
                            {screen.person.has_pin === false ? "Manager's 4-digit PIN" : "Enter your 4-digit PIN"}
                        </p>
                        <div className="my-4 flex gap-4" aria-label={`${pin.length} of 4 digits entered`}>
                            {[0, 1, 2, 3].map((i) => (
                                <span key={i} className={cn("size-5 rounded-full border-2 border-primary transition-colors", i < pin.length && "bg-primary")} />
                            ))}
                        </div>
                        {screen.error ? (
                            <p role="alert" data-testid="kiosk-error" className="mb-3 flex items-center gap-2 text-base font-medium text-destructive">
                                <XCircle className="size-5" /> {screen.error}
                            </p>
                        ) : busy ? (
                            <Loader2 className="mb-3 size-6 animate-spin text-primary" aria-label="Checking" />
                        ) : (
                            <div className="mb-3 h-6" />
                        )}
                        <div className="grid w-full grid-cols-3 gap-3" role="group" aria-label="PIN pad">
                            {DIGITS.map((d) => <PadKey key={d} onPress={() => press(d)} disabled={busy}>{d}</PadKey>)}
                            <PadKey onPress={home} disabled={busy} small>Cancel</PadKey>
                            <PadKey onPress={() => press("0")} disabled={busy}>0</PadKey>
                            <PadKey onPress={() => { pinRef.current = pinRef.current.slice(0, -1); setPin(pinRef.current); }} disabled={busy} small label="Delete last digit">
                                <Delete className="mx-auto size-6" />
                            </PadKey>
                        </div>
                        <p className="mt-4 text-center text-sm text-muted-foreground">No PIN yet? Set one in the ProShifts app: Me → Clock-in PIN.</p>
                    </div>
                )}

                {screen.kind === "done" && (
                    <div className="mx-auto mt-10 space-y-3 text-center" role="status">
                        <div className={cn("mx-auto flex size-20 items-center justify-center rounded-full",
                            screen.tone === "break" ? "bg-warning/15 text-warning" : screen.tone === "back" ? "bg-primary/10 text-primary" : "bg-success/15 text-success")}>
                            {screen.tone === "break" ? <Coffee className="size-10" /> : screen.tone === "back" ? <Play className="size-10" /> :
                             screen.tone === "bye" ? <Smile className="size-10" /> : <CheckCircle2 className="size-10" />}
                        </div>
                        <h2 className="text-3xl font-bold">{screen.title}</h2>
                        {screen.lines.map((l, i) => <p key={i} className="text-lg text-muted-foreground">{l}</p>)}
                    </div>
                )}

                {screen.kind === "error" && (
                    <div className="mx-auto mt-10 space-y-3 text-center" role="alert" data-testid="kiosk-error">
                        <div className="mx-auto flex size-20 items-center justify-center rounded-full bg-destructive/10 text-destructive">
                            {screen.locked ? <Lock className="size-10" /> : <XCircle className="size-10" />}
                        </div>
                        <p className="text-xl font-semibold text-foreground">{screen.message}</p>
                        <button type="button" onClick={home} className="text-base text-muted-foreground underline">Back to the list</button>
                    </div>
                )}
            </section>

            <footer className="mt-6 text-center text-xs text-muted-foreground">
                {session?.company ?? ""} · Your PIN is personal. Don&apos;t share it.
            </footer>
        </main>
    );
}

function PadKey({ children, onPress, disabled, small, label }: { children: React.ReactNode; onPress: () => void; disabled?: boolean; small?: boolean; label?: string }) {
    return (
        <button
            type="button"
            onClick={onPress}
            disabled={disabled}
            aria-label={label}
            className={cn(
                "h-20 rounded-2xl border border-border bg-card font-semibold text-foreground shadow-sm transition-transform active:scale-95 active:bg-primary/10 disabled:opacity-50",
                small ? "text-base text-muted-foreground" : "text-3xl"
            )}
        >
            {children}
        </button>
    );
}
