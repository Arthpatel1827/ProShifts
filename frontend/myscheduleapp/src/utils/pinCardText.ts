// Text for the profile's Clock-in PIN card (components/PinCard.tsx).
export type PinStatus = { is_set: boolean; set_at: string | null; can_show?: boolean };

export function pinCardText(status: PinStatus | null): { subtitle: string; action: string } {
    if (!status) return { subtitle: 'Loading…', action: 'Create PIN' };
    if (!status.is_set) return { subtitle: "You haven't created one yet. You'll need it for the punch-in tablet.", action: 'Create PIN' };
    if (status.can_show === false) return { subtitle: 'Change your PIN once to see it here.', action: 'Change PIN' };
    const set = status.set_at ? new Date(status.set_at).toLocaleDateString('en-CA', { month: 'short', day: 'numeric' }) : null;
    return { subtitle: `Only you can see it.${set ? ` Set ${set}.` : ''}`, action: 'Change PIN' };
}
