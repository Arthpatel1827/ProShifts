import test from 'node:test';
import assert from 'node:assert/strict';
import { canWorkRole, eligibleFor, invitableRoles, isOwnerLevel, roleLevel, MANAGER, SUPERVISOR, TEAM } from '../roles';

test('levels match the server', () => {
    assert.deepEqual(['Owner', 'General Manager', 'manager', 'Supervisor', 'Staff', 'Cook', null].map(roleLevel),
                     [5, 4, 3, 2, 1, 1, 1]);
    assert.equal(isOwnerLevel('General Manager'), true);
    assert.equal(isOwnerLevel('Manager'), false);
});

test('own level or below, never above', () => {
    assert.equal(canWorkRole(SUPERVISOR, TEAM), true);
    assert.equal(canWorkRole(SUPERVISOR, SUPERVISOR), true);
    assert.equal(canWorkRole(SUPERVISOR, MANAGER), false);
    assert.equal(canWorkRole(TEAM, TEAM), true);
});

test('only an owner can hand out owner or general manager', () => {
    const all = ['Owner', 'General Manager', 'Manager', 'Barista'].map(name => ({ name }));
    assert.deepEqual(invitableRoles(all, 'Manager').map(r => r.name), ['Manager', 'Barista']);
    assert.deepEqual(invitableRoles(all, 'General Manager').map(r => r.name), ['Manager', 'Barista']);
    assert.equal(invitableRoles(all, 'Owner').length, 4);
});


const groups = [
    { role_id: 1, role_name: 'Manager', level: 3, employees: [{ user_id: 1, name: 'Mia', role: 'Manager', level: 3 }] },
    { role_id: 2, role_name: 'Supervisor', level: 2, employees: [{ user_id: 2, name: 'Sol', role: 'Supervisor', level: 2 }] },
    { role_id: 3, role_name: 'Cook', level: 1, employees: [{ user_id: 3, name: 'Cal', role: 'Cook', level: 1 }] },
    { role_id: 4, role_name: 'Barista', level: 1, employees: [{ user_id: 4, name: 'Bea', role: 'Barista', level: 1 }] },
    { role_id: 5, role_name: 'Owner', level: 5, employees: [{ user_id: 5, name: 'Oli', role: 'Owner', level: 5 }] },
];

test('a cook shift: cooks first, then other team members and leaders, never owners', () => {
    const names = eligibleFor(groups[2], groups).map(e => e.person.name);
    assert.deepEqual(names, ['Cal', 'Bea', 'Sol', 'Mia']);
    assert.equal(eligibleFor(groups[2], groups)[0].ownRole, true);
});

test('a supervisor shift: supervisors and managers, not team members', () => {
    assert.deepEqual(eligibleFor(groups[1], groups).map(e => e.person.name), ['Sol', 'Mia']);
});

test('a manager shift: only managers (supervisors are below)', () => {
    assert.deepEqual(eligibleFor(groups[0], groups).map(e => e.person.name), ['Mia']);
});

test('works with an older server that sends no levels', () => {
    const old = groups.map(g => ({ role_id: g.role_id, role_name: g.role_name,
                                   employees: g.employees.map(({ level, ...p }) => p) }));
    assert.deepEqual(eligibleFor(old[1], old).map(e => e.person.name), ['Sol', 'Mia']);
});

test('who starts on the admin dashboard and sees attendance review (pilot QA)', () => {
    // RootNavigator: roleLevel >= MANAGER. General Managers were sent to the employee home before.
    const admin = (r: string) => roleLevel(r) >= MANAGER;
    assert.equal(admin('Owner'), true);
    assert.equal(admin('General Manager'), true);
    assert.equal(admin('manager'), true);
    assert.equal(admin('Supervisor'), false);
    assert.equal(admin('Cook'), false);
});
