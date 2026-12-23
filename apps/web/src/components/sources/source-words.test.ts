import { describe, expect, it } from 'vitest';
import type { SourceSummary, SourceType } from '@/lib/api/sources';
import type { CrawlProgressData } from '@/lib/hooks/sources';
import {
  crawlProgress,
  currentPage,
  pagePath,
  patternLines,
  siteAddress,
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

const progress = {
  source_id: 's',
  pages_crawled: 12,
  max_pages: 50,
  current_url: 'https://docs.example.com/guide/refunds?x=1',
  percentage: 24,
};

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
    expect(sourceState('completed')).toBe('read');
    expect(sourceState('completed', 3, true)).toBe('reading');
    expect(sourceState('partial')).toBe('partial');
    expect(sourceState(undefined)).toBe('waiting');
  });

  it('does not call a source unread when stopping a second read left its pages', () => {
    expect(sourceState('pending', 40)).toBe('partial');
    expect(sourceState('pending', 0)).toBe('waiting');
  });

  it('reads page addresses, and survives ones that cannot be read', () => {
    expect(pagePath('https://x.com/caf%C3%A9?tab=1')).toBe('/café?tab=1');
    expect(pagePath('https://x.com/caf%E9')).toBe('/caf%E9');
    expect(pagePath('file:///notes/50% off.md')).toBe('/notes/50% off.md'.replace(' ', '%20'));
    expect(pagePath('notes/plan.md')).toBe('notes/plan.md');
  });

  it('says how a crawl is going', () => {
    expect(crawlProgress(undefined)).toEqual({
      sentence: 'Finding the first pages.',
      percent: null,
    });
    expect(crawlProgress(progress)).toEqual({ sentence: 'Twelve pages so far.', percent: 24 });
    expect(crawlProgress({ ...progress, documents_stored: 1, errors: 2, percentage: 180 })).toEqual(
      {
        sentence: 'One page so far. Two would not load.',
        percent: 100,
      }
    );
    expect(currentPage(progress)).toBe('/guide/refunds');
  });

  it('has no percentage when the worker only reports documents', () => {
    const documentsOnly = { source_id: 's', documents_stored: 3 } as CrawlProgressData;
    expect(crawlProgress(documentsOnly)).toEqual({
      sentence: 'Three pages so far.',
      percent: null,
    });
  });

  it('takes an address the way people type it', () => {
    expect(siteAddress('docs.example.com/guide')).toBe('https://docs.example.com/guide');
    expect(siteAddress(' http://localhost:3000 ')).toBe('http://localhost:3000');
    expect(siteAddress('refunds')).toBeNull();
    expect(siteAddress('how do refunds work')).toBeNull();
    expect(siteAddress('ftp://example.com')).toBeNull();
    expect(siteAddress('')).toBeNull();
  });

  it('writes a place without the parts nobody reads', () => {
    expect(sourcePlace('https://www.example.com/')).toBe('example.com');
    expect(sourcePlace('file:///srv/notes')).toBe('/srv/notes');
  });

  it('reads patterns one a line', () => {
    expect(patternLines(' /docs/.* \n\n/api/.*')).toEqual(['/docs/.*', '/api/.*']);
  });
});
