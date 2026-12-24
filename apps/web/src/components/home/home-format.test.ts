import { describe, expect, it } from 'vitest';

import { allDone } from './home-format';

describe('allDone', () => {
  it('reads right for one task and for many', () => {
    expect(allDone(1)).toBe('its one task is done');
    expect(allDone(6)).toBe('all six done');
  });
});
