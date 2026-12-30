import { describe, expect, it } from 'vitest';
import type { TeamActivityItem } from '@/lib/api/activity';
import type { NetMessage } from '@/lib/api/net';
import {
  ago,
  LIVE,
  messagesInView,
  openingWords,
  placeOnTrack,
  RESTING,
  streamsFrom,
  threadKey,
  WEEK,
} from './streams';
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

describe('messagesInView', () => {
  const ids = (messages: NetMessage[], projects?: string[]) =>
    messagesInView(messages, projects).map(({ id }) => id);

  it('takes a reply that names no project for part of its conversation', () => {
    const messages = [
      message('m1', 3, { project_id: 'p1' }),
      message('m2', 2),
      message('m3', 2, { thread: 'gh:acme/shop#7', project_id: 'p2' }),
      message('m4', 1, { thread: 'gh:acme/shop#7' }),
    ];
    expect(ids(messages, ['p1'])).toEqual(['m1', 'm2']);
    expect(ids(messages, ['p1', 'p2'])).toEqual(['m1', 'm2', 'm3', 'm4']);
    expect(ids(messages)).toEqual(['m1', 'm2', 'm3', 'm4']);
  });

  it('keeps a conversation about no project, and leaves a task of another one out', () => {
    const messages = [
      message('m1', 4),
      message('m2', 3, { thread: null }),
      message('m3', 2, { thread: 'task:t1' }),
      message('m4', 1, { thread: null, project_id: 'p2' }),
    ];
    expect(ids(messages, ['p1'])).toEqual(['m1', 'm2']);
  });

  it('leaves out a conversation about a project that the reader cannot open', () => {
    const messages = [
      message('m1', 3, { project_closed: true }),
      message('m2', 2),
      message('m3', 1, { thread: null, project_closed: true }),
    ];
    expect(ids(messages, ['p1'])).toEqual([]);
    expect(ids(messages)).toEqual(['m1', 'm2', 'm3']);
  });
});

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

  it('opens a memory, a task and a note to be put right, and a project on its page only', () => {
    const [stream] = streamsFrom(
      [
        item('m1', 6),
        item('t1', 5, { kind: 'task_created', entity_type: 'task', href: '/tasks/t1' }),
        item('c1', 4, {
          kind: 'capture',
          entity_type: 'raw_memory',
          href: '/memory/captures?id=c1',
        }),
        item('p9', 3, { kind: 'entity', entity_type: 'project', href: '/projects?id=p9' }),
        item('e1', 2, { kind: 'entity', entity_type: 'epic', href: '/epics/e1' }),
      ],
      [],
      NAMES
    );
    expect(stream.happenings.map(({ opens, page }) => [opens?.kind, opens?.href, page])).toEqual([
      ['memory', '/entities/m1', null],
      ['task', '/tasks/t1', null],
      ['note', '/memory/captures?id=c1', null],
      [undefined, undefined, '/projects?id=p9'],
      [undefined, undefined, '/epics/e1'],
    ]);
  });

  it('opens a decision made in a conversation as the note it is', () => {
    const [stream] = streamsFrom(
      [],
      [message('m1', 1, { kind: 'decision', decision_memory_id: 'raw 1', body: 'two phases' })],
      NAMES
    );
    expect(stream.happenings[0].opens).toEqual({
      kind: 'note',
      id: 'raw 1',
      href: '/memory/captures?id=raw%201',
    });
  });

  it('shows a step once, however many people the server told', () => {
    const step = (id: string, minutes: number, channel: string) =>
      message(id, minutes, {
        channel,
        thread: 'task:t1',
        project_id: 'p1',
        kind: 'event',
        body: 'Blocked: Batch the queue (task t1)',
      });
    const [stream] = streamsFrom(
      [],
      [step('m1', 30, '@ada'), step('m2', 30, '@grace'), step('m3', 2, '@ada')],
      NAMES
    );
    expect(stream.happenings.map(({ id }) => id)).toEqual(['m1', 'm3']);
  });

  it('keeps the name of a conversation that began before the day did', () => {
    const [stream] = streamsFrom(
      [item('d1', 5000)],
      [message('m1', 5000), message('m2', 5, { body: 'signed off.' })],
      NAMES,
      { since: NOW - 24 * 60 * MINUTE }
    );
    expect(stream.name).toBe('the rounding fix is ready');
    expect(stream.happenings.map(({ id }) => id)).toEqual(['m2']);
  });

  it('goes by the subject once the message that began a conversation is out of reach', () => {
    const reply = message('m2', 5, { body: 'signed off.' });
    const named = (began: number) => {
      const begun = new Map([[threadKey('#reviews', 'gh:acme/shop#61'), NOW - began * MINUTE]]);
      const [{ name, about }] = streamsFrom([], [reply], NAMES, { begun });
      return [name, about];
    };
    expect(named(5000)).toEqual(['shop #61', null]);
    expect(named(5)).toEqual(['signed off.', 'shop #61']);
  });

  it('counts what it does not list, a finished task on its thread included', () => {
    const [stream] = streamsFrom(
      [item('d1', 5)],
      [
        // Two people were told, and it is one task.
        ...['@ada', '@grace'].map(channel =>
          message(`m-${channel}`, 90, {
            channel,
            thread: 'task:t1',
            project_id: 'p1',
            kind: 'event',
            body: 'Completed: Batch the queue (task t1)',
          })
        ),
      ],
      NAMES,
      { totals: [{ project_id: 'p1', events: 9 }] }
    );
    expect(stream.happenings).toHaveLength(2);
    expect(stream.earlier).toBe(7);
  });

  it('adds up what it does not list of everything else', () => {
    const streams = streamsFrom(
      [item('n1', 1, { project_id: null, project_name: null })],
      [],
      NAMES,
      {
        totals: [
          { project_id: null, events: 4 },
          { project_id: 'hidden', events: 2 },
        ],
      }
    );
    expect(streams.map(({ name, earlier }) => [name, earlier])).toEqual([['everything else', 5]]);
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
      {
        totals: [
          { project_id: 'p1', events: 42 },
          { project_id: null, events: 1 },
          // One the viewer can't name lands beside what has no project.
          { project_id: 'p9', events: 5 },
        ],
      }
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
