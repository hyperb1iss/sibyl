import { describe, expect, it } from 'vitest';
import type { SynthesisSourcePack, SynthesisSourceReference } from '@/lib/api/memory';
import {
  forReading,
  gapSentences,
  leftOutSentences,
  privateSourceCount,
  sourceIdsOf,
} from './synthesis-words';

function source(id: string, name: string, metadata = {}): SynthesisSourceReference {
  return {
    id,
    type: 'decision',
    name,
    content_preview: '',
    score: 1,
    source: null,
    origin: 'context_pack',
    relation: null,
    metadata,
  };
}

function pack(changes: Partial<SynthesisSourcePack>): SynthesisSourcePack {
  return {
    section_id: 'section:01',
    title: 'Overview',
    query: 'overview',
    source_ids: [],
    sources: [],
    hidden_count: 0,
    redaction_count: 0,
    correction_count: 0,
    correction_reasons: {},
    freshness: {},
    unresolved_claims: [],
    ...changes,
  };
}

const packs = [
  pack({
    source_ids: ['graph_entity:decision_283bb4dff9c1', 'raw_capture:4c5e', 'raw_capture:cut'],
    sources: [
      source('graph_entity:decision_283bb4dff9c1', 'Charge when the parcel ships'),
      source('raw_capture:4c5e', 'Ship in two phases.', { visibility: 'private' }),
      source('raw_capture:cut', 'Early capture works. The hol...'),
    ],
  }),
];

describe('forReading', () => {
  it('drops the bookkeeping and links sources by name', () => {
    const written = [
      '# How orders work',
      '',
      'Run: `synthesis:86`',
      'Output type: `handbook`',
      'Audience: new engineers',
      'Verification: `pass`',
      '',
      '## Overview',
      '',
      '- Charge when the parcel ships: Then nothing needs a refund. [graph_entity:decision_283bb4dff9c1]',
      '- Ship in two phases.: Ship in two phases. Backfill first. [raw_capture:4c5e]',
      '- Early capture works. The hol...: Early capture works. The hold ends by itself. [raw_capture:cut]',
      '',
      'Sources: `graph_entity:decision_283bb4dff9c1`, `raw_capture:4c5e`',
      'Hidden context omitted: 1',
      'Freshness: `raw_capture:4c5e`=2026-12-23',
      '',
      '## Verification Gaps',
      '',
      '- Overview: no_citable_sources (overview)',
    ].join('\n');

    expect(forReading(written, packs)).toBe(
      [
        '## Overview',
        '',
        '- **[Charge when the parcel ships](/entities/decision_283bb4dff9c1)**. Then nothing needs a refund.',
        '- **[Ship in two phases.](/memory/sources/4c5e)** Backfill first.',
        '- **[Early capture works.](/memory/sources/cut)** The hold ends by itself.',
      ].join('\n')
    );
  });

  it('keeps prose, naming the sources it cites and leaving other links alone', () => {
    expect(
      forReading('We charge late [raw_capture:4c5e]. See [the docs](https://a.test).', packs)
    ).toBe(
      'We charge late ([Ship in two phases.](/memory/sources/4c5e)). See [the docs](https://a.test).'
    );
  });
});

describe('what is missing', () => {
  it('says one gap once, however many ways it was found', () => {
    const gap = { section_id: 's', title: 'Risks', query: 'risks', missing_source_ids: [] };
    expect(
      gapSentences([
        { ...gap, reason: 'no_materialized_sources' },
        { ...gap, reason: 'no_citable_sources' },
        { ...gap, reason: 'unresolved_claim', query: 'Refunds take two days' },
        { ...gap, reason: 'something_new' },
      ])
    ).toEqual([
      'Nothing in memory covers "Risks" yet.',
      'Nobody has settled this yet: Refunds take two days',
      'Something is missing from "Risks".',
    ]);
  });

  it('says why memories were left out', () => {
    expect(
      leftOutSentences([
        pack({ hidden_count: 2, correction_reasons: { lifecycle_superseded: 1 } }),
        pack({ redaction_count: 1, correction_reasons: { superseded_by_source_id: 1 } }),
      ])
    ).toEqual([
      'Some memories were left out because a newer one replaced them.',
      "Some memories were left out because you can't read them, or they are no longer current.",
      'Some are named but not quoted, because their words are hidden.',
    ]);
    expect(leftOutSentences(packs)).toEqual([]);
  });
});

describe('counting sources', () => {
  it('counts a memory once across sections', () => {
    expect(sourceIdsOf([...packs, ...packs])).toHaveLength(3);
    expect(privateSourceCount([...packs, ...packs])).toBe(1);
  });
});
