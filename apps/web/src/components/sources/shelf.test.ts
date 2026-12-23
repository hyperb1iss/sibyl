import { describe, expect, it } from 'vitest';
import type { SourceSummary } from '@/lib/api/sources';
import { DEFAULT_SHELF, shelve } from './shelf';

const docs: SourceSummary = {
  id: 'docs',
  type: 'source',
  name: 'Stripe docs',
  description: 'Payments',
  metadata: {
    url: 'https://docs.stripe.com',
    source_type: 'website',
    crawl_status: 'completed',
    document_count: 40,
    last_crawled: '2026-12-01T00:00:00Z',
  },
};
const notes: SourceSummary = {
  id: 'notes',
  type: 'source',
  name: 'Acme notes',
  description: '',
  metadata: {
    url: 'file:///srv/notes',
    source_type: 'local',
    crawl_status: 'partial',
    document_count: 120,
    last_crawled: '2026-12-20T00:00:00Z',
  },
};

function ids(changes: Partial<Parameters<typeof shelve>[1]>) {
  return shelve([docs, notes], { ...DEFAULT_SHELF, find: '', ...changes }).map(({ id }) => id);
}

describe('shelve', () => {
  it('puts the last one read first until told otherwise', () => {
    expect(ids({})).toEqual(['notes', 'docs']);
    expect(ids({ sort: 'pages' })).toEqual(['notes', 'docs']);
    expect(ids({ sort: 'name' })).toEqual(['notes', 'docs']);
    expect(shelve([notes, docs], { show: 'all', sort: 'name', find: '' })[0]?.id).toBe('notes');
  });

  it('narrows by what a source is and how it went', () => {
    expect(ids({ show: 'sites' })).toEqual(['docs']);
    expect(ids({ show: 'folders' })).toEqual(['notes']);
    expect(ids({ show: 'partial' })).toEqual(['notes']);
    expect(ids({ show: 'failed' })).toEqual([]);
  });

  it('finds by name, note and address', () => {
    expect(ids({ find: 'stripe.com' })).toEqual(['docs']);
    expect(ids({ find: 'PAYMENTS' })).toEqual(['docs']);
    expect(ids({ find: 'acme' })).toEqual(['notes']);
    expect(ids({ find: 'acme', show: 'sites' })).toEqual([]);
  });
});
