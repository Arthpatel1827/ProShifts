import { test } from 'node:test';
import assert from 'node:assert/strict';
import { hoursText, kindLabel, noteOk, periodText, shortDate } from '../attendanceText';

test('hours read naturally', () => {
    assert.equal(hoursText(7.5), '7.5 h');
    assert.equal(hoursText(44), '44 h');
    assert.equal(hoursText(0.25), '15 min');
    assert.equal(hoursText(0), '0 h');
});

test('kinds have labels, unknown ones are readable', () => {
    assert.equal(kindLabel('missed_break'), 'Missed eating period');
    assert.equal(kindLabel('something_new'), 'something new');
});

test('dates and periods', () => {
    assert.equal(shortDate('2026-11-02'), 'Nov 2');
    assert.equal(periodText('2026-11-02', '2026-11-15'), 'Nov 2 – Nov 15');
});

test('a closing note is required', () => {
    assert.equal(noteOk(' '), false);
    assert.equal(noteOk('ok'), true);
});
