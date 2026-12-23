import { describe, expect, it } from 'vitest';
import { browseHeadline } from './browse-headline';
import { countOfKind, pluralKind, splitKinds } from './kinds';

describe('splitKinds', () => {
  it('puts what was learned before the work, biggest first, and drops empty kinds', () => {
    const { memories, work } = splitKinds({
      task: 21,
      decision: 12,
      idea: 0,
      claim: 4,
      error_pattern: 12,
      project: 5,
    });
    expect(memories.map(({ kind }) => kind)).toEqual(['decision', 'error_pattern', 'claim']);
    expect(work.map(({ kind }) => kind)).toEqual(['task', 'project']);
  });
});

describe('kind names', () => {
  it('pluralizes the words people see, not the type names', () => {
    expect(pluralKind('error_pattern')).toBe('gotchas');
    expect(pluralKind('procedure')).toBe('how-tos');
    expect(pluralKind('person')).toBe('people');
    expect(countOfKind('plan', 1)).toBe('1 plan');
    expect(countOfKind('claim', 2048)).toBe('2,048 facts');
  });
});

describe('browseHeadline', () => {
  const view = {
    kind: undefined,
    search: '',
    found: { count: 50, more: true },
    total: 48,
    projectCount: 0,
  };

  it('counts what there is', () => {
    expect(browseHeadline(view)).toBe('48 memories.');
    expect(browseHeadline({ ...view, kind: 'error_pattern', total: 12 })).toBe('12 gotchas.');
  });

  it('gives no number it cannot stand behind', () => {
    expect(browseHeadline({ ...view, total: undefined })).toBe('memories.');
    expect(browseHeadline({ ...view, total: undefined, projectCount: 2 })).toBe(
      'memories in 2 projects.'
    );
    expect(browseHeadline({ ...view, search: 'refund' })).toBe('50+ found.');
  });

  it('says when a search came up empty', () => {
    expect(browseHeadline({ ...view, search: 'zebra', found: { count: 0, more: false } })).toBe(
      'nothing found.'
    );
  });
});
