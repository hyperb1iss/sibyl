import { describe, expect, it } from 'vitest';
import type { MemoryCorrectionResponse } from '@/lib/api/memory';
import { noteIdFrom, previewSentences } from './correction-actions';

const preview: MemoryCorrectionResponse = {
  allowed: true,
  applied: false,
  source_id: 'raw-1',
  action: 'hide',
  reason: 'same_scope_write_allowed',
  target_lifecycle_state: 'active',
  target_lifecycle_flags: ['hidden'],
  updated_review_state: null,
  affected_source_ids: ['raw-1'],
  affected_derived_ids: [],
  reversible: true,
  recall_impact: { excluded_from_recall: true },
  synthesis_impact: { excluded_from_synthesis: true },
  audit_action: 'memory.correction.hide',
  policy_reasons: ['same_scope_write_allowed'],
  metadata: {},
};

describe('previewSentences', () => {
  it('says what agents lose, what goes with it and whether it can be undone', () => {
    expect(
      previewSentences({ ...preview, affected_derived_ids: ['raw-1', 'pattern_1', 'pattern_2'] })
    ).toEqual([
      'Agents stop recalling it, and it stays out of anything written from memory.',
      'So do the 2 things made from it.',
      'It can be brought back later.',
    ]);
  });

  it('warns when there is no way back', () => {
    expect(previewSentences({ ...preview, reversible: false }).at(-1)).toBe(
      "This can't be undone."
    );
  });

  it('says whose copy is left when the words are meant to go', () => {
    const copy = 'Whoever saved it may still have a private copy in captures.';
    const words = (action: string, copied: boolean) =>
      previewSentences({ ...preview, action }, copied);

    expect(words('delete', true)).toContain(copy);
    expect(words('redact', true)).toContain(copy);
    expect(words('hide', true)).not.toContain(copy);
    expect(words('restore', true)).not.toContain(copy);
    expect(words('delete', false)).not.toContain(copy);
  });

  it('says what a restore gives back', () => {
    expect(
      previewSentences({
        ...preview,
        recall_impact: { excluded_from_recall: false },
        affected_derived_ids: ['raw-1', 'pattern_1'],
      })
    ).toEqual(['Agents can recall it again.', 'So can the one thing made from it.']);
  });

  it('says what stays away, and does not count it among what comes back', () => {
    expect(
      previewSentences({
        ...preview,
        recall_impact: {
          excluded_from_recall: false,
          outdated_entity_ids: ['pattern_1'],
          note: 'An entry keeps its text. Share it with target_scope=private',
          command_note: 'An entry keeps its text. Share it: `sibyl admin memory share raw-1`',
        },
        affected_derived_ids: ['raw-1', 'pattern_1', 'pattern_2'],
      })
    ).toEqual([
      'Agents can recall it again.',
      'So can the one thing made from it.',
      'An entry keeps its text. Share it: `sibyl admin memory share raw-1`.',
    ]);
  });

  it('explains a refusal, and never repeats a code it does not know', () => {
    expect(
      previewSentences({ ...preview, allowed: false, reason: 'missing_replacement_source' })
    ).toEqual(['Say which note replaces it.']);
    expect(previewSentences({ ...preview, allowed: false, reason: 'nothing_to_restore' })).toEqual([
      "This note isn't hidden, so there is nothing to bring back.",
    ]);
    expect(previewSentences({ ...preview, allowed: false, reason: 'project_mismatch' })).toEqual([
      "You don't have the rights to change this note.",
    ]);
  });
});

describe('noteIdFrom', () => {
  it('takes an ID or a link to the note', () => {
    expect(noteIdFrom(' raw-2 ')).toBe('raw-2');
    expect(noteIdFrom('https://sibyl.test/memory/captures?link=linked&id=raw-2')).toBe('raw-2');
    expect(noteIdFrom('/memory/sources/cli%3Amanual?projects=a')).toBe('cli:manual');
    expect(noteIdFrom('  ')).toBeNull();
  });
});
