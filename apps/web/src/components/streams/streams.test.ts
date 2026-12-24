import { describe, expect, it } from 'vitest';
import type { TeamActivityItem } from '@/lib/api/activity';
import type { NetMessage } from '@/lib/api/net';
import { ago, openingWords, placeOnTrack, streamsFrom } from './streams';

const NOW = Date.parse('2026-12-24T12:00:00Z');
const MINUTE = 60_000;
const at = (minutes: number) => new Date(NOW - minutes * MINUTE).toISOString();
const NAMES = new Map([['p1', 'Orders']]);

function item(id: string, minutes: number, over: Partial<TeamActivityItem> = {}): TeamActivityItem {
  return {
    kind: 'decision',
    id,
    title: `title of ${id}`,
    entity_type: 'decision',
    project_id: 'p1',
    project_name: 'Orders',
    actor_id: 'ada',
    actor_name: 'Ada',
    actor_avatar_url: null,
    actor_kind: 'user',
    at: at(minutes),
    href: `/entities/${id}`,
    ...over,
  } as TeamActivityItem;
}

function message(id: string, minutes: number, over: Partial<NetMessage> = {}): NetMessage {
  return {
    id,
    channel: '#reviews',
    thread: 'gh:acme/shop#61',
    kind: 'message',
    body: 'the rounding fix is ready. please look.',
    project_id: null,
    author: { user_id: 'grace', name: 'Grace', email: null, agent: 'codex', session: null },
    api_key_id: null,
    decision_memory_id: null,
    created_at: at(minutes),
    cursor: id,
    ...over,
  };
}

describe('streamsFrom', () => {
  it('gives each project and each conversation a stream, the one that moved last first', () => {
    const streams = streamsFrom(
      [item('d1', 30)],
      [message('m1', 20), message('m2', 5, { body: 'signed off.' })],
      NAMES
    );
    expect(streams.map(({ name, about }) => [name, about])).toEqual([
      ['the rounding fix is ready', 'shop #61'],
      ['Orders', null],
    ]);
    expect(streams[0].happenings.map(({ words }) => words)).toEqual([
      'the rounding fix is ready. please look.',
      'signed off.',
    ]);
    expect(streams[0].doers).toEqual([
      { id: 'grace', name: 'Grace', avatarUrl: null, agent: 'Codex' },
    ]);
    expect(streams[0].talk).toEqual({ channel: '#reviews', thread: 'gh:acme/shop#61' });
    expect(streams[1].talk).toBeNull();
  });

  it('reads what the server wrote about a task as a step in its project', () => {
    const [stream] = streamsFrom(
      [],
      [
        message('m1', 3, {
          channel: '@ada',
          thread: 'task:t1',
          project_id: 'p1',
          kind: 'event',
          body: 'Blocked: Batch the queue (task t1)\nwaiting on a key',
        }),
      ],
      NAMES
    );
    expect(stream.name).toBe('Orders');
    expect(stream.happenings[0]).toMatchObject({
      verb: 'got stuck on',
      words: 'Batch the queue',
      opens: { kind: 'task', id: 't1' },
    });
    expect(stream.talk).toBeNull();
  });

  it('counts a finished task and a decision made in a conversation once', () => {
    const streams = streamsFrom(
      [
        item('t1', 2, { kind: 'task_completed', entity_type: 'task', title: 'Batch the queue' }),
        item('d1', 4),
      ],
      [
        message('m1', 2, {
          thread: 'task:t1',
          project_id: 'p1',
          kind: 'event',
          body: 'Completed: Batch the queue (task t1)',
        }),
        message('m2', 4, { kind: 'decision', decision_memory_id: 'd1', body: 'two phases' }),
      ],
      NAMES
    );
    expect(streams.flatMap(({ happenings }) => happenings.map(({ verb }) => verb))).toEqual([
      'finished a task',
      'decided',
    ]);
  });

  it('keeps what has no project, and leaves a word in somebody’s ear out', () => {
    const streams = streamsFrom(
      [item('n1', 1, { project_id: null })],
      [message('m1', 1, { channel: '@ada', thread: null })],
      NAMES
    );
    expect(streams.map(({ name }) => name)).toEqual(['everything else']);
  });
});

describe('openingWords', () => {
  it('takes the first sentence and cuts a long one between words', () => {
    expect(openingWords('ran it twice. all good.')).toBe('ran it twice');
    expect(openingWords('is v1.2 out yet? asking for search')).toBe('is v1.2 out yet?');
    expect(openingWords(`first ${'word '.repeat(30)}`).length).toBeLessThanOrEqual(72);
  });
});

describe('placeOnTrack', () => {
  const happen = (minutes: number) =>
    streamsFrom([item(`i${minutes}`, minutes)], [], NAMES)[0].happenings[0];

  it('puts now at the right end and a day ago at the left', () => {
    expect(ago(NOW, NOW)).toBe(0);
    expect(ago(NOW - 24 * 60 * MINUTE, NOW)).toBe(1);
    expect(placeOnTrack([happen(0)], NOW, 440, 44).placed[0].x).toBe(396);
  });

  it('queues what would overlap, and counts what no longer fits', () => {
    const crowd = Array.from({ length: 20 }, (_, index) => happen(20 - index));
    const { placed, more } = placeOnTrack(crowd, NOW, 440, 44);
    const spots = placed.map(({ x }) => x);
    for (let index = 1; index < spots.length; index++)
      expect(spots[index - 1] - spots[index]).toBeGreaterThanOrEqual(44);
    expect(Math.min(...spots)).toBeGreaterThanOrEqual(44);
    expect(placed.length + more).toBe(20);
  });
});
