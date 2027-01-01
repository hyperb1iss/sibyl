import { describe, expect, it } from 'vitest';
import type { SourceSummary, SourceType } from '@/lib/api/sources';
import {
  pagePath,
  readingProgress,
  sourceNotes,
  sourcePlace,
  sourceState,
  sourcesHeadline,
} from './source-words';

function source(type: SourceType, pages: number): SourceSummary {
  return {
    id: `${type}-${pages}`,
    type: 'source',
    name: type,
    description: '',
    metadata: { source_type: type, document_count: pages },
  };
}

describe('source words', () => {
  it('leads with how much has been read', () => {
    expect(sourcesHeadline([])).toBe('nothing to read yet.');
    expect(sourcesHeadline([source('website', 220), source('api_docs', 120)])).toBe(
      'two sites, 340 pages.'
    );
    expect(sourcesHeadline([source('website', 1), source('local', 4)])).toBe(
      'one site and one folder, five pages.'
    );
    expect(sourcesHeadline([source('local', 1)])).toBe('one folder, one file.');
  });

  it('calls a source being read as soon as someone starts it', () => {
    expect(sourceState('local', 'completed')).toBe('read');
    expect(sourceState('local', 'completed', 3, true)).toBe('reading');
    expect(sourceState('local', 'partial')).toBe('partial');
    expect(sourceState('local', undefined)).toBe('waiting');
  });

  it('does not call a source unread when stopping a second read left its pages', () => {
    expect(sourceState('local', 'pending', 40)).toBe('partial');
    expect(sourceState('local', 'pending', 0)).toBe('waiting');
  });

  it('never calls a website one that is being read', () => {
    expect(sourceState('local', 'in_progress', 3)).toBe('reading');
    expect(sourceState('website', 'in_progress', 3)).toBe('partial');
    expect(sourceState('website', 'in_progress', 0)).toBe('waiting');
    expect(sourceState('website', 'completed', 3)).toBe('read');
  });

  it('says once that a website is not read again', () => {
    const notRead =
      'Sibyl no longer reads websites. The pages of this one can still be read and searched.';
    expect(sourceNotes('website', null)).toEqual([notRead]);
    expect(sourceNotes('api_docs', 'One page failed.')).toEqual(['One page failed.', notRead]);

    const fromServer = 'Sibyl no longer reads websites. No page of this one was stored.';
    expect(sourceNotes('website', fromServer)).toEqual([fromServer]);

    expect(sourceNotes('local', null)).toEqual([]);
    expect(sourceNotes('local', 'One file failed.')).toEqual(['One file failed.']);
  });

  it('reads page addresses, and survives ones that cannot be read', () => {
    expect(pagePath('https://x.com/caf%C3%A9?tab=1')).toBe('/café?tab=1');
    expect(pagePath('https://x.com/caf%E9')).toBe('/caf%E9');
    expect(pagePath('file:///notes/50% off.md')).toBe('/notes/50% off.md'.replace(' ', '%20'));
    expect(pagePath('notes/plan.md')).toBe('notes/plan.md');
  });

  it('says how reading a folder is going', () => {
    expect(readingProgress(undefined)).toBe('Finding the first files.');
    expect(readingProgress({ source_id: 's', documents_stored: 12 })).toBe('Twelve files so far.');
    expect(readingProgress({ source_id: 's', documents_stored: 1, errors: 2 })).toBe(
      'One file so far. Two would not load.'
    );
  });

  it('writes a place without the parts nobody reads', () => {
    expect(sourcePlace('https://www.example.com/')).toBe('example.com');
    expect(sourcePlace('file:///srv/notes')).toBe('/srv/notes');
  });
});
