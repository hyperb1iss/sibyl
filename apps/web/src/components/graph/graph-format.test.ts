import { describe, expect, it } from 'vitest';
import { graphHeadline } from './graph-format';

const map = { nodes: 76, edges: 165, areas: 6, searchTerm: '', types: [], matches: 0 };

describe('graphHeadline', () => {
  it('says how much is on the map', () => {
    expect(graphHeadline(map)).toBe('76 things in six areas.');
    expect(graphHeadline({ ...map, areas: 1 })).toBe('76 things, 165 connections.');
    expect(graphHeadline({ ...map, nodes: 1, edges: 0, areas: 0 })).toBe(
      'one thing, not connected yet.'
    );
  });

  it('says what a search or a kind came to', () => {
    expect(graphHeadline({ ...map, searchTerm: ' refund ', matches: 3 })).toBe(
      'three things called refund.'
    );
    expect(graphHeadline({ ...map, searchTerm: 'xyz' })).toBe('nothing called xyz.');
    expect(graphHeadline({ ...map, types: ['error_pattern'], matches: 1 })).toBe('one gotcha.');
    expect(graphHeadline({ ...map, types: ['task', 'idea'], matches: 25 })).toBe('25 things.');
  });
});
