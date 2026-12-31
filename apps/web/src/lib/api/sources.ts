import type { BaseMetadata } from './shared';
import { fetchApi } from './transport';

export interface SourceMetadata extends BaseMetadata {
  crawl_status?: CrawlStatus;
  source_type?: SourceType;
  document_count?: number;
  total_tokens?: number;
  last_crawled?: string;
  url?: string;
  tags?: string[];
  crawl_error?: string;
}

export type CrawlStatus = 'pending' | 'in_progress' | 'completed' | 'failed' | 'partial';

/** Type for source types */
export type SourceType = 'website' | 'github' | 'local' | 'api_docs';

export interface LocalSourceData {
  path: string;
  name: string;
  description: string;
  tags: string[];
}

export interface SourceSummary {
  id: string;
  type: string;
  name: string;
  description: string;
  created_at?: string;
  updated_at?: string;
  metadata: {
    url?: string;
    source_type?: SourceType;
    crawl_status?: CrawlStatus;
    document_count?: number;
    total_tokens?: number;
    total_entities?: number;
    last_crawled?: string;
    crawl_error?: string;
    tags?: string[];
  };
}

export interface SourceListResponse {
  mode: string;
  entities: SourceSummary[];
  total: number;
  filters: Record<string, unknown>;
}

export interface CrawlSource {
  id: string;
  name: string;
  url: string;
  source_type: SourceType;
  description: string | null;
  crawl_status: CrawlStatus;
  document_count: number;
  chunk_count: number;
  last_crawled_at: string | null;
  last_error: string | null;
  created_at: string;
  include_patterns: string[];
  exclude_patterns: string[];
}

export const sourcesApi = {
  list: () =>
    fetchApi<{ sources: CrawlSource[]; total: number }>('/sources').then(data => ({
      mode: 'list',
      entities: data.sources.map(s => ({
        id: s.id,
        type: 'source',
        name: s.name,
        description: s.description || '',
        created_at: s.created_at,
        updated_at: s.last_crawled_at || s.created_at,
        metadata: {
          url: s.url,
          source_type: s.source_type,
          crawl_status: s.crawl_status,
          document_count: s.document_count,
          last_crawled: s.last_crawled_at ?? undefined,
          crawl_error: s.last_error ?? undefined,
        },
      })),
      total: data.total,
      filters: {},
    })),

  get: (id: string) => fetchApi<CrawlSource>(`/sources/${id}`),

  /** Adds a folder on the server. */
  create: (source: { name: string; url: string; description?: string }) =>
    fetchApi<CrawlSource>('/sources', {
      method: 'POST',
      body: JSON.stringify({
        name: source.name,
        url: source.url,
        description: source.description || null,
      }),
    }),

  delete: (id: string) =>
    fetchApi<void>(`/sources/${id}`, {
      method: 'DELETE',
    }),

  // Read the folder of a source
  crawl: (id: string) =>
    fetchApi<{ source_id: string; status: string; message: string }>(`/sources/${id}/ingest`, {
      method: 'POST',
      body: JSON.stringify({
        generate_embeddings: true,
      }),
    }),

  // Count the documents of a source again
  sync: (id: string) =>
    fetchApi<{ source_id: string; status: string; message: string }>(`/sources/${id}/sync`, {
      method: 'POST',
    }),

  // Stop reading a source
  cancelCrawl: (id: string) =>
    fetchApi<{ source_id: string; status: string; message: string }>(`/sources/${id}/cancel`, {
      method: 'POST',
    }),

  // Get crawl status
  status: (id: string) =>
    fetchApi<{
      source_id: string;
      running: boolean;
      documents_crawled?: number;
      errors?: number;
    }>(`/sources/${id}/status`),
};
