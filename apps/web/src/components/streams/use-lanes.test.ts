import { renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { Stream } from './streams';
import { useLanes } from './use-lanes';

/** Streams by name, the one that moved last first. */
const moving = (names: string) =>
  [...names].map(key => ({ key, name: key, happenings: [] }) as unknown as Stream);

function lanes(names: string) {
  const { result, rerender } = renderHook(
    ({ now, isHeld }: { now: string; isHeld: boolean }) => useLanes(moving(now), isHeld),
    { initialProps: { now: names, isHeld: false } }
  );
  return (now: string, isHeld = false) => {
    rerender({ now, isHeld });
    return result.current.map(({ key }) => key).join('');
  };
}

describe('useLanes', () => {
  it('leaves the lanes at the top where they are while they take turns', () => {
    const next = lanes('abcdef');
    expect(next('dcbaef')).toBe('abcdef');
  });

  it('raises a lane further down that starts moving', () => {
    const next = lanes('abcdef');
    expect(next('fabcde')).toBe('fabcde');
  });

  it('puts a new lane at the top', () => {
    const next = lanes('abc');
    expect(next('nabc')).toBe('nabc');
  });

  it('moves nothing while it is held, and catches up after', () => {
    const next = lanes('abcdef');
    expect(next('fabcde', true)).toBe('abcdef');
    expect(next('nfabcde', true)).toBe('abcdefn');
    expect(next('nfabcde')).toBe('nfabcde');
  });

  it('raises what came while it was held, also where few lanes are up', () => {
    const next = lanes('ab');
    expect(next('nab', true)).toBe('abn');
    expect(next('nab')).toBe('nab');
    // Only the one that came late. The others take turns as before.
    expect(next('bna')).toBe('nab');
  });

  it('lets a lane go when it is still, and does not count it', () => {
    const next = lanes('abcdef');
    expect(next('cdef')).toBe('cdef');
    expect(next('fcde')).toBe('cdef');
  });
});
