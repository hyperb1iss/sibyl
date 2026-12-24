import { describe, expect, it } from 'vitest';
import type { TeamActivityItem } from '@/lib/api/activity';
import type { NetMessage } from '@/lib/api/net';
import { ago, LIVE, openingWords, placeOnTrack, RESTING, streamsFrom, WEEK } from './streams';
import { laneUp } from './use-streams';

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

  it('counts what a project did beyond what is listed', () => {
    const streams = streamsFrom(
      [item('d1', 1), item('d2', 2), item('n1', 3, { project_id: null })],
      // The decision shows up in its conversation. Its project still has it listed.
      [message('m1', 1, { kind: 'decision', decision_memory_id: 'd1' })],
      NAMES,
      [
        { project_id: 'p1', events: 42 },
        { project_id: null, events: 1 },
        // One the viewer can't name lands beside what has no project.
        { project_id: 'p9', events: 5 },
      ]
    );
    expect(Object.fromEntries(streams.map(({ name, earlier }) => [name, earlier]))).toEqual({
      Orders: 40,
      'the rounding fix is ready': 0,
      'everything else': 5,
    });
  });
});

describe('laneUp', () => {
  const HOUR = 60;
  const one = (project: string, minutes: number) =>
    streamsFrom(
      [item(project, minutes, { project_id: project, project_name: project })],
      [],
      NAMES
    );

  it('shows what moved lately, and names the rest', () => {
    const { lanes, earlier, scale } = laneUp([...one('a', 5), ...one('b', 5 * HOUR)], [], NOW);
    expect([lanes, earlier].map(each => each.map(({ name }) => name))).toEqual([['a'], ['b']]);
    expect(scale).toBe(LIVE);
  });

  it('keeps the latest up when nothing has moved for hours', () => {
    const night = Array.from({ length: 8 }, (_, i) => one(`p${i}`, (9 + i) * HOUR)).flat();
    const { lanes, earlier, scale } = laneUp(night, [], NOW);
    expect([lanes.length, earlier.length]).toEqual([6, 2]);
    expect(scale).toBe(RESTING);
  });

  it('reaches back a week when the day was empty', () => {
    const { lanes, scale } = laneUp([], one('a', 50 * HOUR), NOW);
    expect(lanes).toHaveLength(1);
    expect(scale).toBe(WEEK);
    expect(laneUp([], [], NOW).lanes).toEqual([]);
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
  const lane = (minutes: number[], earlier = 0) => ({
    ...streamsFrom(
      minutes.map(each => item(`i${each}`, each)),
      [],
      NAMES
    )[0],
    earlier,
  });

  it('puts now at the right end and the end of the span at the left', () => {
    for (const scale of [LIVE, RESTING, WEEK]) {
      expect(ago(NOW, NOW, scale)).toBe(0);
      expect(ago(NOW - scale.span, NOW, scale)).toBe(1);
    }
    expect(placeOnTrack(lane([0]), NOW, LIVE, 440).placed[0].x).toBe(396);
  });

  it('queues what would overlap, and counts what no longer fits', () => {
    const crowd = Array.from({ length: 20 }, (_, index) => index + 1);
    const { placed, more } = placeOnTrack(lane(crowd), NOW, LIVE, 440);
    const spots = placed.map(({ x }) => x);
    for (let index = 1; index < spots.length; index++)
      expect(spots[index - 1] - spots[index]).toBeGreaterThanOrEqual(44);
    expect(Math.min(...spots)).toBeGreaterThanOrEqual(60);
    expect(placed.length + more).toBe(20);
  });

  it('leaves room to say how many more there were', () => {
    const day = 24 * 60;
    expect(placeOnTrack(lane([day]), NOW, LIVE, 440)).toMatchObject({
      placed: [{ x: 0 }],
      more: 0,
    });
    expect(placeOnTrack(lane([day], 7), NOW, LIVE, 440)).toEqual({ placed: [], more: 8 });
    expect(placeOnTrack(lane([5], 7), NOW, LIVE, 440)).toMatchObject({ more: 7 });
  });
});
