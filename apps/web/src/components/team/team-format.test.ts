import { describe, expect, it } from 'vitest';
import type { TeamActivityCounts, TeamActivityItem, TeamActivityPerson } from '@/lib/api/activity';
import { activityLook } from '@/lib/constants/activity';
import { cardSpan } from './people-grid';
import {
  fixtureMessages,
  fixturePeople,
  fixturePresence,
  fixtureRecent,
} from './team-activity.fixtures';
import { didParts, feedDays, inWords, roomFor, roomHeadline, teamDid } from './team-format';

// Midday, so an hour or two either way stays on the same local day.
const NOON = new Date(2026, 9, 8, 12).getTime();
const MINUTE = 60_000;
const NO_COUNTS: TeamActivityCounts = {
  captures: 0,
  tasks_created: 0,
  tasks_completed: 0,
  decisions: 0,
  notes: 0,
  procedures: 0,
  other: 0,
};

describe('words', () => {
  it('joins a list the way a person would', () => {
    expect(inWords([])).toBe('');
    expect(inWords(['a'])).toBe('a');
    expect(inWords(['a', 'b'])).toBe('a and b');
    expect(inWords(['a', 'b', 'c'])).toBe('a, b and c');
  });

  it('names the two biggest kinds and counts every other one in the rest', () => {
    const did = (counts: Partial<TeamActivityCounts>) =>
      didParts({ ...NO_COUNTS, ...counts }).map(({ count, word }) => `${count} ${word}`);

    expect(did({})).toEqual([]);
    expect(did({ decisions: 1 })).toEqual(['1 decision']);
    expect(did({ other: 3 })).toEqual(['3 saved']);
    expect(did({ decisions: 12, notes: 2, procedures: 7, other: 33, tasks_created: 1 })).toEqual([
      '1 task opened',
      '12 decisions',
      '7 how-tos',
      '35 more',
    ]);
    expect(did({ tasks_completed: 5, tasks_created: 3 })).toEqual([
      '5 tasks done',
      '3 tasks opened',
    ]);
    // "2 more" here would read as more tasks.
    expect(did({ tasks_completed: 5, other: 2 })).toEqual(['5 tasks done', '2 saved']);
  });

  it('adds everyone up', () => {
    const one = { counts: { ...NO_COUNTS, decisions: 2, tasks_completed: 1 } };
    const two = { counts: { ...NO_COUNTS, decisions: 3 } };
    expect(teamDid([one, two] as TeamActivityPerson[])).toEqual([
      { kind: 'done', count: 1, word: 'task done' },
      { kind: 'decision', count: 5, word: 'decisions' },
    ]);
  });
});

describe('roomFor', () => {
  const people = fixturePeople(NOON).map(person => ({ ...person, counts: NO_COUNTS }));
  const since = new Date(NOON - 24 * 60 * MINUTE).toISOString();

  it('puts agents with their people, whoever is listening first', () => {
    const grace = fixturePresence(NOON);
    grace.watching = [{ ...grace.watching[0], user_id: 'user_grace', agent: 'Codex' }];
    const room = roomFor(people, grace, fixtureMessages(NOON), since);

    expect(room.around.map(entry => entry.person.name)).toEqual(['Grace Hopper', 'Ada Lovelace']);
    const [first] = room.around;
    // Heard in presence and in the feed, and still one agent.
    expect(first.agents).toHaveLength(1);
    expect(first.agents[0]).toMatchObject({ name: 'Codex', listening: true });
    expect(first.said?.body).toMatch(/^The race is fixed/);
    expect(room.quiet).toHaveLength(4);
    expect(room.agentCount).toBe(2);
    expect(roomHeadline(room)).toBe('two people, two agents at work.');
    expect(room.listeningCount).toBe(1);
  });

  it('leaves out talk from before the window, and strangers', () => {
    const late = new Date(NOON - 20 * MINUTE).toISOString();
    const room = roomFor(people, null, fixtureMessages(NOON), late);
    expect(room.around.map(entry => entry.person.name)).toEqual(['Grace Hopper']);

    const strangers = roomFor([], fixturePresence(NOON), fixtureMessages(NOON), since);
    expect(strangers.around).toEqual([]);
    expect(strangers.listeningCount).toBe(0);
    expect(roomHeadline(strangers)).toBe('all quiet.');
  });

  it('counts only the picked projects as work, and still says who is listening', () => {
    const feed = fixtureMessages(NOON);
    const [ada, grace] = feed.messages;
    feed.messages = [
      { ...ada, project_id: 'project_web' },
      { ...grace, project_id: 'project_core' },
    ];
    // Ada listens and Grace posted a moment ago, but presence names no project.
    const presence = fixturePresence(NOON);

    const core = roomFor(people, presence, feed, since, ['project_core']);
    expect(core.around.map(entry => entry.person.name)).toEqual(['Grace Hopper']);
    expect(core.quiet.find(entry => entry.person.name === 'Ada Lovelace')).toMatchObject({
      listening: true,
      said: null,
    });
    expect(core.listeningCount).toBe(1);
    expect(roomHeadline(core)).toBe('one person, one agent at work.');

    const ops = roomFor(people, presence, feed, since, ['project_ops']);
    expect(roomHeadline(ops)).toBe('all quiet.');
    expect(roomHeadline(roomFor(people, presence, feed, since, []))).toBe(
      'two people, two agents at work.'
    );
  });

  it('asks the whole feed how far back it reaches, not the picked part of it', () => {
    const feed = fixtureMessages(NOON);
    const [ada, grace] = feed.messages;
    const before = new Date(Date.parse(since) - MINUTE).toISOString();
    feed.messages = [
      { ...ada, project_id: 'project_web', created_at: before },
      { ...grace, project_id: 'project_core' },
    ];
    const room = roomFor(people, null, { ...feed, more: true }, since, ['project_core']);
    expect(room.agentCount).toBe(1);
  });

  it('does not count agents when older messages in the window are out of reach', () => {
    const room = roomFor(people, null, { ...fixtureMessages(NOON), more: true }, since);
    expect(room.agentCount).toBeNull();
    expect(roomHeadline(room)).toBe('two people at work.');
  });
});

describe('feedDays', () => {
  const [template] = fixtureRecent(NOON);
  let sequence = 0;
  function item(
    kind: TeamActivityItem['kind'],
    actor: string,
    agoMinutes: number,
    entityType: string | null = null
  ): TeamActivityItem {
    sequence += 1;
    return {
      ...template,
      id: `i-${sequence}`,
      kind,
      entity_type: entityType,
      actor_id: actor,
      at: new Date(NOON - agoMinutes * MINUTE).toISOString(),
    };
  }
  const shape = (items: TeamActivityItem[]) =>
    feedDays(items).map(day => day.entries.map(entry => entry.items.length));

  it('folds three of a kind from one stretch, even with something else between', () => {
    const items = [
      item('decision', 'ada', 1),
      item('note', 'ada', 2),
      item('decision', 'ada', 3),
      item('decision', 'ada', 4),
    ];
    expect(shape(items)).toEqual([[3, 1]]);
  });

  it('leaves two of a kind alone', () => {
    expect(shape([item('note', 'ada', 1), item('note', 'ada', 2)])).toEqual([[1, 1]]);
  });

  it('never folds across people, days, or different kinds of entity', () => {
    expect(
      shape([
        item('note', 'ada', 1),
        item('note', 'ada', 2),
        item('note', 'grace', 3),
        item('note', 'ada', 4),
      ])
    ).toEqual([[1, 1, 1, 1]]);
    expect(
      shape([
        item('note', 'ada', 1),
        item('note', 'ada', 2),
        item('note', 'ada', 24 * 60),
        item('note', 'ada', 24 * 60 + 1),
      ])
    ).toEqual([
      [1, 1],
      [1, 1],
    ]);
    expect(
      shape([
        item('entity', 'ada', 1, 'pattern'),
        item('entity', 'ada', 2, 'pattern'),
        item('entity', 'ada', 3, 'rule'),
      ])
    ).toEqual([[1, 1, 1]]);
  });

  it('keeps a fold the same entry while newer ones join it', () => {
    const before = [item('note', 'ada', 2), item('note', 'ada', 3), item('note', 'ada', 4)];
    const after = [item('note', 'ada', 1), ...before];
    expect(feedDays(after)[0].entries[0].key).toBe(feedDays(before)[0].entries[0].key);
  });
});

describe('activityLook', () => {
  const [template] = fixtureRecent(NOON);

  it('gives every kind of item a solid block that carries its own text color', () => {
    for (const recent of fixtureRecent(NOON)) {
      expect(activityLook(recent).fill).toMatch(/\bbg-fill-\w+.*\btext-fill-(ink|paper)\b/);
    }
  });

  it('tells a task opened from one finished', () => {
    expect(activityLook({ ...template, kind: 'task_created', entity_type: 'task' })).toMatchObject({
      label: 'new task',
      verb: 'opened',
    });
    expect(
      activityLook({ ...template, kind: 'task_completed', entity_type: 'task' })
    ).toMatchObject({ label: 'done', verb: 'finished' });
  });
});

describe('cardSpan', () => {
  it('fills every row, however many people there are', () => {
    for (let count = 1; count <= 13; count += 1) {
      let column = 0;
      for (let index = 0; index < count; index += 1) {
        const width = Number(cardSpan(index, count).at(-1));
        // A card never wraps onto the next row and leaves a hole behind it.
        expect(column + width).toBeLessThanOrEqual(6);
        column = (column + width) % 6;
      }
      expect(column).toBe(0);
    }
  });
});
