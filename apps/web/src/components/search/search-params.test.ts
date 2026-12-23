import { describe, expect, it } from 'vitest';
import {
  countFilters,
  MODE_FILTERS,
  noteFilters,
  parseSearchMode,
  searchHeadline,
} from './search-params';

describe('search params', () => {
  it('reads the note filters out of the address', () => {
    const params = new URLSearchParams(
      'q=refund&people=ada%2C%20nova%2C&after=2026-12-01&before=2026-12-24&scope=project&scope_key=p1'
    );

    expect(noteFilters(params)).toEqual({
      source_id: undefined,
      memory_scope: 'project',
      scope_key: 'p1',
      participants: ['ada', 'nova'],
      labels: undefined,
      thread_id: undefined,
      occurred_after: '2026-12-01T00:00:00Z',
      occurred_before: '2026-12-24T23:59:59Z',
    });
  });

  it('searches only your own notes unless the address says otherwise', () => {
    expect(noteFilters(new URLSearchParams()).memory_scope).toBe('private');
  });

  it('counts the filters a mode uses and no others', () => {
    const params = new URLSearchParams('types=task&types=decision&since=&labels=launch');

    expect(countFilters(params, MODE_FILTERS.knowledge)).toBe(2);
    expect(countFilters(params, MODE_FILTERS.all)).toBe(1);
    expect(countFilters(params, MODE_FILTERS.docs)).toBe(0);
  });

  it('falls back to everything for a mode it does not know', () => {
    expect(parseSearchMode('memory')).toBe('memory');
    expect(parseSearchMode('nonsense')).toBe('all');
    expect(parseSearchMode(null)).toBe('all');
  });
});

describe('searchHeadline', () => {
  it('says what was found', () => {
    const search = { query: 'refund', count: 24, mode: 'all' as const, wholePages: false };

    expect(searchHeadline(search)).toBe('24 things about refund.');
    expect(searchHeadline({ ...search, count: 0 })).toBe('nothing about refund.');
    expect(searchHeadline({ ...search, count: 1, mode: 'docs' })).toBe('one passage about refund.');
    expect(searchHeadline({ ...search, count: 2, mode: 'docs', wholePages: true })).toBe(
      'two pages about refund.'
    );
    expect(searchHeadline({ ...search, count: 3, mode: 'code' })).toBe(
      'three code examples about refund.'
    );
  });

  it('leaves a long question to the field above it', () => {
    const query = 'what happens to a refund when the parcel already shipped';

    expect(searchHeadline({ query, count: 5, mode: 'all', wholePages: false })).toBe(
      'five things found.'
    );
    expect(searchHeadline({ query, count: 0, mode: 'all', wholePages: false })).toBe(
      'nothing like that.'
    );
  });
});
