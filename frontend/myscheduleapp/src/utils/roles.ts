// Role levels, the same as the server (backend/utils/roles.py):
//   Owner 5 > General Manager 4 > Manager 3 > Supervisor 2 > team member 1
// Team members are Staff and every custom role (Barista, Cashier, Cook, ...).
export const OWNER = 5;
export const GENERAL_MANAGER = 4;
export const MANAGER = 3;
export const SUPERVISOR = 2;
export const TEAM = 1;

const LEVELS: Record<string, number> = {
    'owner': OWNER, 'general manager': GENERAL_MANAGER, 'manager': MANAGER, 'supervisor': SUPERVISOR,
};

export function roleLevel(name?: string | null): number {
    return LEVELS[(name ?? '').trim().toLowerCase()] ?? TEAM;
}

export const isOwnerLevel = (name?: string | null) => roleLevel(name) >= GENERAL_MANAGER;

/** Can someone at `personLevel` work a shift for a role at `shiftRoleLevel`? Own level or below. */
export function canWorkRole(personLevel: number, shiftRoleLevel: number): boolean {
    return personLevel >= shiftRoleLevel;
}

/** Roles a person with `callerRole` may give to someone they invite (only an Owner adds Owners/GMs). */
export function invitableRoles<T extends { name: string }>(roles: T[], callerRole?: string | null): T[] {
    const caller = roleLevel(callerRole);
    return roles.filter(r => roleLevel(r.name) < GENERAL_MANAGER || caller === OWNER);
}

export type LevelPerson = { user_id: number; name: string; role?: string | null; level?: number };
export type LevelGroup = { role_id: number | null; role_name: string; level?: number; employees: LevelPerson[] };

/**
 * Everyone who may work shifts for `group`'s role: the people who hold it first, then everyone
 * else at that level or above (team members can cover any team role; the server warns about
 * a different role). Owners and general managers are left out: they don't work shifts here.
 */
export function eligibleFor(group: LevelGroup, groups: LevelGroup[]): { person: LevelPerson; ownRole: boolean }[] {
    const need = group.level ?? roleLevel(group.role_name);
    const own = group.employees.map(person => ({ person, ownRole: true }));
    const seen = new Set(group.employees.map(e => e.user_id));
    const others: { person: LevelPerson; ownRole: boolean }[] = [];
    for (const g of groups) {
        if (g === group) continue;
        for (const p of g.employees) {
            const lvl = p.level ?? roleLevel(p.role ?? g.role_name);
            if (seen.has(p.user_id) || lvl >= GENERAL_MANAGER || !canWorkRole(lvl, need)) continue;
            seen.add(p.user_id);
            others.push({ person: { ...p, role: p.role ?? g.role_name }, ownRole: false });
        }
    }
    others.sort((a, b) => (a.person.level ?? 1) - (b.person.level ?? 1) || a.person.name.localeCompare(b.person.name));
    return [...own, ...others];
}
