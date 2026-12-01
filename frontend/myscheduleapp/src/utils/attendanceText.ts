// Small, tested helpers for the attendance screens.

export const KIND_LABELS: Record<string, string> = {
    late_arrival: 'Late arrival', repeated_lates: 'Repeated lates', early_departure: 'Left early',
    worked_beyond_shift: 'Worked past shift', missed_clock_in: 'Missed clock-in', no_show: 'No-show',
    missed_clock_out: 'Missed clock-out', auto_punch_out: 'Auto punch-out', unscheduled_punch: 'No shift',
    missed_break: 'Missed eating period', approaching_overtime: 'Heading into overtime', overtime: 'Overtime',
};

export const kindLabel = (kind: string) => KIND_LABELS[kind] ?? kind.replace(/_/g, ' ');

export const SEVERITY_COLORS = { exception: '#DC2626', warning: '#D97706', info: '#2563EB' } as const;

/** 7.5 → "7.5 h", 7 → "7 h", 0.25 → "15 min". */
export function hoursText(hours: number): string {
    if (hours > 0 && hours < 1) return `${Math.round(hours * 60)} min`;
    return `${Math.round(hours * 100) / 100} h`;
}

/** "2026-11-02" → "Nov 2". */
export function shortDate(iso: string): string {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
    if (!m) return iso;
    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    return `${months[Number(m[2]) - 1]} ${Number(m[3])}`;
}

export const periodText = (start: string, end: string) => `${shortDate(start)} – ${shortDate(end)}`;

/** Closing an exception needs a note of at least two characters (the server checks it too). */
export const noteOk = (note: string) => note.trim().length >= 2;
