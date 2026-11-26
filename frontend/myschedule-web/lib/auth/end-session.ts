import { FLASK_URL } from "@/lib/auth/refresh";
import { clearSessionCookies, getRefreshToken } from "@/lib/auth/session";

/** Sign out whoever is signed in on this browser: revoke their refresh token on the server
 *  (best effort) and delete the session cookies. Used when a browser becomes the shared
 *  punch-in tablet, so no manager stays signed in on it. */
export async function endBrowserSession() {
    const refreshToken = await getRefreshToken();
    if (refreshToken) {
        await fetch(`${FLASK_URL}/auth/logout`, {
            method: "POST",
            headers: { Authorization: `Bearer ${refreshToken}` },
        }).catch(() => { });
    }
    await clearSessionCookies();
}
