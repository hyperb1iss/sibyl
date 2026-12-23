import { describe, expect, it } from 'vitest';
import type { MemorySourceInspectResponse } from '@/lib/api/memory';
import { noteFindings, noteStanding } from './note-standing';

function source(changes: Partial<MemorySourceInspectResponse>): MemorySourceInspectResponse {
  return {
    id: 'raw-1',
    lifecycle: {},
    reflection_findings: [],
    ...changes,
  } as MemorySourceInspectResponse;
}

describe('noteStanding', () => {
  it('has nothing to say about a note nobody touched', () => {
    expect(noteStanding(source({}))).toBeNull();
    expect(noteStanding(source({ lifecycle: { state: 'active', flags: [] } }))).toBeNull();
  });

  it('puts gone before hidden, and names what someone marked', () => {
    const lifecycles = [
      { state: 'deleted', flags: ['hidden'] },
      { state: 'active', flags: ['sensitive', 'hidden'] },
      { state: 'contested', flags: [], action: 'mark_stale' },
      { state: 'contested', flags: [] },
    ];
    expect(lifecycles.map(lifecycle => noteStanding(source({ lifecycle }))?.split('.')[0])).toEqual(
      ['Deleted', 'Hidden', 'Marked out of date', 'Marked as unreliable']
    );
  });
});

describe('noteFindings', () => {
  it('leaves out what people did, codes for reasons, and the note itself', () => {
    expect(
      noteFindings(
        source({
          reflection_findings: [
            { id: 'a', kind: 'stale', action: 'mark_stale', reason: 'old' },
            {
              id: 'b',
              kind: 'duplicate',
              reason: 'duplicate_candidate',
              related_source_ids: ['raw-1', 'raw-9'],
            },
          ],
        })
      )
    ).toEqual([{ id: 'b', text: 'It repeats another note', reason: null, relatedIds: ['raw-9'] }]);
  });
});
