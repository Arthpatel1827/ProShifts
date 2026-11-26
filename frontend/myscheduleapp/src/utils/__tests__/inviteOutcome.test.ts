import test from 'node:test';
import assert from 'node:assert/strict';
import { inviteOutcome } from '../inviteOutcome';

test('says the email was sent only when it was', () => {
    const r = inviteOutcome('a@b.test', { emailSent: true, tempPassword: null });
    assert.equal(r.title, 'Invite sent ✓');
    assert.match(r.body, /a@b\.test/);
});

test('shows the temporary password when the email was not sent', () => {
    const r = inviteOutcome('a@b.test', { emailSent: false, tempPassword: 'Tmp-123' });
    assert.match(r.title, /email not sent/);
    assert.match(r.body, /Tmp-123/);
    assert.doesNotMatch(r.body, /has been sent/);
});

test('never claims an email went out when the server says nothing', () => {
    for (const res of [undefined, null, {}]) {
        assert.doesNotMatch(inviteOutcome('a@b.test', res as any).body, /has been sent/);
    }
});
