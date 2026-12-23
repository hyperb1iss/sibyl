import { describe, expect, it } from 'vitest';
import type { SourceAdapter, SourceImportStatusResponse } from '@/lib/api/memory';
import { importKinds, refusalFor } from './import-kinds';
import { importHeadline, importParts } from './import-progress';

function run(
  status: SourceImportStatusResponse['status'],
  progress: Partial<SourceImportStatusResponse['progress']> = {}
): SourceImportStatusResponse {
  return {
    status,
    progress: {
      imported_count: 0,
      skipped_count: 0,
      dedupe_count: 0,
      error_count: 0,
      attachment_count: 0,
      extraction_pending_count: 0,
      raw_memory_count: 0,
      ...progress,
    },
  } as SourceImportStatusResponse;
}

describe('importHeadline', () => {
  it('says how much is in and whether it is over', () => {
    const some = { imported_count: 1840 };
    expect(importHeadline(run('pending'))).toBe('starting.');
    expect(importHeadline(run('running', some))).toBe('1,840 in so far.');
    expect(importHeadline(run('completed', some))).toBe('all 1,840 are in.');
    expect(importHeadline(run('completed'))).toBe('nothing new in it.');
    expect(importHeadline(run('failed', some))).toBe('it stopped at 1,840.');
    expect(importHeadline(run('canceled', some))).toBe('called off at 1,840.');
  });
});

describe('importParts', () => {
  it('counts repeats once, though the server also counts them as skipped', () => {
    const parts = importParts(
      run('running', { imported_count: 10, skipped_count: 5, dedupe_count: 3 })
    );
    expect(parts.map(({ words, count }) => [words, count])).toEqual([
      ['brought in', 10],
      ['already here', 3],
      ['left out', 2],
    ]);
  });
});

describe('importKinds', () => {
  it('offers what the server can read from a path, and keeps kinds it has no words for', () => {
    const adapters = ['document_url', 'notes_app', 'imap', 'mbox'].map(
      name => ({ name, display_name: `${name} files` }) as SourceAdapter
    );
    expect(importKinds(adapters).map(({ name, title }) => [name, title])).toEqual([
      ['mbox', 'a mail archive'],
      ['imap', 'a live mailbox'],
      ['notes_app', 'notes_app files'],
    ]);
  });
});

describe('refusalFor', () => {
  it('explains a refusal without repeating the server', () => {
    expect(refusalFor(new Error('{"detail":"source_import_path_denied"}'))).toMatch(
      /isn't in the import folder/
    );
    expect(refusalFor(new Error('{"detail":"something_else"}'))).toBe(
      "That didn't start. Check the path, then try again."
    );
  });
});
