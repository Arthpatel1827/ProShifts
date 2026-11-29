import { test } from 'node:test';
import assert from 'node:assert/strict';
import { dayOptions, formatMinutes, fromHHMM, nextWeekMonday, publishAtValue, stepMinutes, toHHMM } from '../publishTime';

test('day chips start today and are labelled', () => {
    const days = dayOptions(new Date(2027, 2, 4), 3);   // Thu Mar 4 2027
    assert.deepEqual(days.map(d => d.iso), ['2027-03-04', '2027-03-05', '2027-03-06']);
    assert.deepEqual(days.map(d => d.top), ['Today', 'Tomorrow', 'Sat']);
    assert.equal(days[0].bottom, 'Mar 4');
});

test('times step in either direction and wrap around midnight', () => {
    assert.equal(stepMinutes(17 * 60, 15), 17 * 60 + 15);
    assert.equal(stepMinutes(0, -15), 23 * 60 + 45);
    assert.equal(stepMinutes(23 * 60 + 45, 15), 0);
});

test('12-hour labels and 24-hour values', () => {
    assert.equal(formatMinutes(0), '12:00 AM');
    assert.equal(formatMinutes(12 * 60 + 5), '12:05 PM');
    assert.equal(formatMinutes(17 * 60 + 30), '5:30 PM');
    assert.equal(toHHMM(8 * 60 + 5), '08:05');
    assert.equal(fromHHMM('17:00'), 1020);
    assert.equal(fromHHMM('bad', 60), 60);
    assert.equal(fromHHMM('25:00', 60), 60);
});

test('publish_at is store wall-clock time without an offset', () => {
    assert.equal(publishAtValue('2027-03-05', 8 * 60 + 30), '2027-03-05T08:30');
});

test('next week starts on the following Monday', () => {
    assert.equal(nextWeekMonday(new Date(2027, 2, 4)), '2027-03-08');   // Thu -> next Mon
    assert.equal(nextWeekMonday(new Date(2027, 2, 7)), '2027-03-08');   // Sun -> next day
    assert.equal(nextWeekMonday(new Date(2027, 2, 8)), '2027-03-15');   // Mon -> a week later
});
