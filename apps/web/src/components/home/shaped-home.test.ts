import { describe, expect, it } from 'vitest';
import type { HomeSection } from '@/lib/api/home';
import type { NetMessage } from '@/lib/api/net';
import { leadLine, rows, unanswered } from './shaped-home';

const said = (who: string, thread: string, at: number) =>
  ({
    author: { user_id: who, name: who },
    thread,
    created_at: `2026-12-24T09:${at}:00Z`,
  }) as unknown as NetMessage;

const section = (title: string, width: 'full' | 'half') =>
  ({ part: 'team', title, width, why: 'team' }) as HomeSection;

describe('unanswered', () => {
  const letter = said('Grace', 'pr#58', 20);

  it('waits until the reader writes in that thread again', () => {
    expect(
      unanswered([letter], [said('Ada', 'pr#58', 10), said('Ada', 'pr#61', 30)], 'Ada')
    ).toEqual([letter]);
    expect(unanswered([letter], [said('Ada', 'pr#58', 30)], 'Ada')).toEqual([]);
  });

  it('leaves out their own messages and notices about tasks', () => {
    expect(unanswered([said('Ada', '', 20), said('Grace', 'task:1', 20)], [], 'Ada')).toEqual([]);
  });
});

describe('leadLine', () => {
  it('names whoever is waiting, then their own work, then says nothing', () => {
    const grace = said('Grace', 'a', 20);
    expect(leadLine([grace, said('Grace', 'b', 21)], 3)).toBe('Grace is waiting for you.');
    expect(leadLine([grace, said('Alan', 'b', 21)], 3)).toBe('two people are waiting for you.');
    expect(leadLine([], 3)).toBe('three things on your plate.');
    expect(leadLine([], 0)).toBeNull();
  });
});

describe('rows', () => {
  it('pairs halves that follow each other', () => {
    const laid = rows([
      section('a', 'half'),
      section('b', 'half'),
      section('c', 'half'),
      section('d', 'full'),
    ]);
    expect(laid.map(row => row.map(({ title }) => title))).toEqual([['a', 'b'], ['c'], ['d']]);
  });
});
