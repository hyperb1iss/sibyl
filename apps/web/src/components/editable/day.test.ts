import { describe, expect, it } from 'vitest';
import { dayLabel, daysUntil, parseDay, toDayValue } from './day';

// Late in the evening, when the date in London is already tomorrow's.
const now = new Date(2026, 11, 23, 22, 30);

describe('due days', () => {
  it('keeps a plain date on the day it names, whatever the time zone', () => {
    const day = parseDay('2026-12-30');
    expect([day.getFullYear(), day.getMonth(), day.getDate(), day.getHours()]).toEqual([
      2026, 11, 30, 0,
    ]);
    expect(toDayValue(day)).toBe('2026-12-30');
  });

  it('counts whole days from today', () => {
    expect(daysUntil('2026-12-23', now)).toBe(0);
    expect(daysUntil('2026-12-24', now)).toBe(1);
    expect(daysUntil('2026-12-20', now)).toBe(-3);
  });

  it('reads near days as words and far ones as dates', () => {
    expect(
      ['2026-12-23', '2026-12-24', '2026-12-27', '2026-12-22', '2026-12-20', '2027-02-03'].map(
        day => dayLabel(day, now)
      )
    ).toEqual(['today', 'tomorrow', 'in 4 days', '1 day late', '3 days late', 'Feb 3, 2027']);
  });
});
