// Picking a "publish later" or auto-schedule time on the phone. Times are the store's
// wall-clock time: the server reads "YYYY-MM-DDTHH:MM" (no offset) in the store's time zone.

export const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
export const WEEKDAYS_SHORT = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const DAY_MIN = 24 * 60;

const pad = (n: number) => String(n).padStart(2, '0');

export const isoDay = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

/** The next `count` days starting today, for day chips. */
export function dayOptions(today: Date, count = 14): { iso: string; top: string; bottom: string }[] {
    return Array.from({ length: count }, (_, i) => {
        const d = new Date(today.getFullYear(), today.getMonth(), today.getDate() + i);
        const wd = WEEKDAYS_SHORT[(d.getDay() + 6) % 7];
        return { iso: isoDay(d), top: i === 0 ? 'Today' : i === 1 ? 'Tomorrow' : wd, bottom: `${MONTHS[d.getMonth()]} ${d.getDate()}` };
    });
}

/** Minutes after midnight, stepped and wrapped around the day. */
export const stepMinutes = (minutes: number, by: number) => ((minutes + by) % DAY_MIN + DAY_MIN) % DAY_MIN;

export function formatMinutes(minutes: number): string {
    const h = Math.floor(minutes / 60), m = minutes % 60;
    return `${h % 12 === 0 ? 12 : h % 12}:${pad(m)} ${h < 12 ? 'AM' : 'PM'}`;
}

export const toHHMM = (minutes: number) => `${pad(Math.floor(minutes / 60))}:${pad(minutes % 60)}`;

export function fromHHMM(value?: string | null, fallback = 17 * 60): number {
    const m = /^(\d{1,2}):(\d{2})$/.exec(value ?? '');
    if (!m) return fallback;
    const h = Number(m[1]), min = Number(m[2]);
    return h < 24 && min < 60 ? h * 60 + min : fallback;
}

/** What the server takes as publish_at: store wall-clock time, no offset. */
export const publishAtValue = (dayIso: string, minutes: number) => `${dayIso}T${toHHMM(minutes)}`;

/** Monday (YYYY-MM-DD) of the week after the one containing `day`. */
export function nextWeekMonday(day: Date): string {
    const d = new Date(day.getFullYear(), day.getMonth(), day.getDate());
    d.setDate(d.getDate() - ((d.getDay() + 6) % 7) + 7);
    return isoDay(d);
}
