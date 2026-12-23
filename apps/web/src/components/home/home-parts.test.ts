import { describe, expect, it } from 'vitest';
import type { Entity } from '@/lib/api';
import type { NetMessage } from '@/lib/api/net';
import { countMemories, getEntityLabel } from '@/lib/constants/entities';
import { latestConversation } from './live-team';
import { nameLines, projectHexes } from './memory-hexes';

const memory = (project: string | null, kind = 'pattern') =>
  ({ entity_type: kind, metadata: { project_id: project } }) as unknown as Entity;

describe('projectHexes', () => {
  const projects = ['a', 'b', 'c'].map(id => ({ id, name: id }));

  it('puts what is stuck first, then the busiest', () => {
    const hexes = projectHexes(
      projects,
      [memory('a'), memory('b'), memory('b', 'decision'), memory(null)],
      new Set(['c'])
    );
    expect(hexes.map(({ id, kinds, stuck }) => [id, kinds, stuck])).toEqual([
      ['c', [], true],
      ['b', ['pattern', 'decision'], false],
      ['a', ['pattern'], false],
    ]);
  });

  it('keeps to what the honeycomb can hold', () => {
    const many = Array.from({ length: 20 }, (_, id) => ({ id: `${id}`, name: `${id}` }));
    expect(projectHexes(many, [], new Set())).toHaveLength(7);
  });
});

describe('nameLines', () => {
  it('wraps between words and cuts what cannot fit', () => {
    expect(nameLines('Orders')).toEqual(['Orders']);
    expect(nameLines('Web store front')).toEqual(['Web store', 'front']);
    expect(nameLines('Internationalization')).toEqual(['Internatio…']);
    expect(nameLines('one two three four five six seven')).toHaveLength(3);
  });
});

describe('latestConversation', () => {
  const message = (id: string, channel: string, thread: string | null) =>
    ({ id, channel, thread }) as unknown as NetMessage;

  it('follows the thread of the newest message', () => {
    const messages = [
      message('1', 'reviews', 'pr'),
      message('2', 'general', null),
      message('3', 'reviews', 'other'),
      message('4', 'reviews', 'pr'),
    ];
    expect(latestConversation(messages).map(({ id }) => id)).toEqual(['1', '4']);
    expect(latestConversation([])).toEqual([]);
  });
});

describe('kinds of memory', () => {
  it('leaves work items out of the count', () => {
    expect(countMemories({ pattern: 3, decision: 2, task: 40, project: 5, epic: 1 })).toBe(5);
  });

  it('names kinds the way people would', () => {
    expect(getEntityLabel('error_pattern')).toBe('gotcha');
    expect(getEntityLabel('procedure')).toBe('how-to');
    expect(getEntityLabel('config_file')).toBe('config file');
  });
});
