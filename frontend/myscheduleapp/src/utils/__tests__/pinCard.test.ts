import test from 'node:test';
import assert from 'node:assert/strict';

import { pinCardText } from '../pinCardText';

test('no PIN yet: create one', () => {
    assert.equal(pinCardText({ is_set: false, set_at: null }).action, 'Create PIN');
});

test('a PIN from before it could be shown: change once', () => {
    const t = pinCardText({ is_set: true, set_at: null, can_show: false });
    assert.equal(t.action, 'Change PIN');
    assert.match(t.subtitle, /Change your PIN once/);
});

test('a showable PIN: only you can see it', () => {
    assert.match(pinCardText({ is_set: true, set_at: '2026-11-26T12:00:00', can_show: true }).subtitle, /Only you can see it/);
});
