import { NextRequest, NextResponse } from "next/server";
import { cookies } from "next/headers";
import { FLASK_URL } from "@/lib/auth/refresh";
import { KIOSK_COOKIE, KIOSK_COOKIE_OPTS } from "@/lib/auth/kiosk";
import { endBrowserSession } from "@/lib/auth/end-session";

/** The tablet, signed in as nobody: trade the manager's one-time setup code for the
 *  tablet's device token (kept in an httpOnly cookie). Anyone signed in here is signed out. */
export async function POST(req: NextRequest) {
    const body = (await req.json().catch(() => null)) as { code?: unknown } | null;
    const code = typeof body?.code === "string" ? body.code.slice(0, 20) : "";
    let res: Response;
    try {
        res = await fetch(`${FLASK_URL}/kiosk/redeem`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ code }),
            cache: "no-store",
        });
    } catch {
        return NextResponse.json({ error: "Can't reach ProShifts right now." }, { status: 502 });
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok || typeof data.token !== "string") {
        return NextResponse.json({ error: data.error ?? "That code isn't valid." }, { status: res.status === 429 ? 429 : 400 });
    }
    await endBrowserSession();
    (await cookies()).set(KIOSK_COOKIE, data.token, KIOSK_COOKIE_OPTS);
    return NextResponse.json({ ok: true, location: data.device?.location_name ?? null });
}
