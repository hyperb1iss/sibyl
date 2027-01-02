import 'server-only';

import { cookies } from 'next/headers';
import { serverOnly } from 'next-dynenv';
import type { StatsResponse } from './api/admin';
import type { Entity, EntityListResponse } from './api/graph';
import type { MemoryScope } from './api/memory';
import type { SearchResponse } from './api/search';
import type { ProjectSummariesResponse, TaskListResponse } from './api/work-items';

// =============================================================================
// Server-Side API Configuration
// =============================================================================

/**
 * Base URL for API calls from the server.
 * In development, we need the full URL since rewrites don't apply server-side.
 * In production, this should be the internal service URL.
 */
const API_BASE = serverOnly('SIBYL_API_URL', 'http://127.0.0.1:3334/api');
const DEFAULT_SERVER_FETCH_TIMEOUT_MS = 5000;

function resolveServerFetchTimeoutMs(): number {
  const raw = serverOnly('SIBYL_SERVER_FETCH_TIMEOUT_MS', String(DEFAULT_SERVER_FETCH_TIMEOUT_MS));
  const parsed = Number.parseInt(raw, 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : DEFAULT_SERVER_FETCH_TIMEOUT_MS;
}

const SERVER_FETCH_TIMEOUT_MS = resolveServerFetchTimeoutMs();

/**
 * Default fetch options for server-side requests.
 */
const DEFAULT_OPTIONS: RequestInit = {
  headers: {
    'Content-Type': 'application/json',
  },
};

function withServerFetchTimeout(signal?: AbortSignal | null): AbortSignal {
  const timeoutSignal = AbortSignal.timeout(SERVER_FETCH_TIMEOUT_MS);
  if (!signal) {
    return timeoutSignal;
  }
  return AbortSignal.any([signal, timeoutSignal]);
}

// =============================================================================
// Core Fetch Utility
// =============================================================================

async function serverFetch<T>(
  endpoint: string,
  options?: RequestInit & { cache?: RequestCache; next?: NextFetchRequestConfig }
): Promise<T> {
  const url = `${API_BASE}${endpoint}`;
  const cookieStore = await cookies();
  const cookieHeader = cookieStore.toString();
  let response: Response;

  try {
    response = await fetch(url, {
      ...DEFAULT_OPTIONS,
      ...options,
      headers: {
        ...DEFAULT_OPTIONS.headers,
        ...options?.headers,
        ...(cookieHeader ? { cookie: cookieHeader } : {}),
      },
      signal: withServerFetchTimeout(options?.signal),
    });
  } catch (error) {
    if (error instanceof Error) {
      if (error.name === 'AbortError' || error.name === 'TimeoutError') {
        throw new Error(`API request timed out after ${SERVER_FETCH_TIMEOUT_MS}ms: ${endpoint}`);
      }
      throw new Error(`API request failed for ${endpoint}: ${error.message}`);
    }
    throw error;
  }

  // Don't attempt server-side token refresh. The backend rotates refresh tokens,
  // and new cookies can't be propagated back to the browser from server components.
  // This would invalidate the browser's refresh token, causing logout loops.
  // Let the client-side code handle 401s and token refresh.
  if (!response.ok) {
    const error = await response.text();
    throw new Error(error || `API error: ${response.status}`);
  }

  return response.json();
}

// =============================================================================
// Cache Configuration Types
// =============================================================================

interface NextFetchRequestConfig {
  revalidate?: number | false;
  tags?: string[];
}

/**
 * Cache strategies for different data types.
 *
 * IMPORTANT: User-specific data MUST use 'no-store' to prevent cross-user
 * data leakage. Next.js data cache keys don't automatically include auth
 * context, so cached responses could be served to the wrong user.
 *
 * - 'force-cache': Use cached data if available (static data only)
 * - 'no-store': Always fetch fresh (user-specific or real-time data)
 */
const CACHE_CONFIG = {
  /** Static data that rarely changes and is not user-specific */
  static: { cache: 'force-cache' as const },

  /**
   * User-specific data - MUST NOT BE CACHED.
   * Even with cookies passed, Next.js cache keys don't include cookie values,
   * so cached data could leak between users/orgs.
   */
  userScoped: { cache: 'no-store' as const },

  /** Real-time data (no caching) */
  realtime: { cache: 'no-store' as const },
} as const;

// =============================================================================
// Server API Functions
// =============================================================================

/**
 * Fetch stats (entity counts).
 * User-scoped: stats are filtered by org, so no caching.
 */
export async function fetchStats(): Promise<StatsResponse> {
  return serverFetch<StatsResponse>('/admin/stats', CACHE_CONFIG.userScoped);
}

/**
 * Fetch paginated entity list.
 * User-scoped: entities are filtered by org/project access.
 */
export async function fetchEntities(params?: {
  entity_type?: string;
  /** Kinds to leave out. Not with entity_type. */
  exclude_types?: readonly string[];
  language?: string;
  category?: string;
  search?: string;
  project_ids?: string[];
  page?: number;
  page_size?: number;
  sort_by?: 'name' | 'created_at' | 'updated_at' | 'entity_type';
  sort_order?: 'asc' | 'desc';
}): Promise<EntityListResponse> {
  const searchParams = new URLSearchParams();
  if (params?.entity_type) searchParams.set('entity_type', params.entity_type);
  for (const kind of params?.exclude_types ?? []) searchParams.append('exclude_types', kind);
  if (params?.language) searchParams.set('language', params.language);
  if (params?.category) searchParams.set('category', params.category);
  if (params?.search) searchParams.set('search', params.search);
  if (params?.project_ids?.length) {
    // FastAPI expects repeated query params for list
    for (const id of params.project_ids) {
      searchParams.append('project_ids', id);
    }
  }
  if (params?.page) searchParams.set('page', params.page.toString());
  if (params?.page_size) searchParams.set('page_size', params.page_size.toString());
  if (params?.sort_by) searchParams.set('sort_by', params.sort_by);
  if (params?.sort_order) searchParams.set('sort_order', params.sort_order);

  const query = searchParams.toString();
  return serverFetch<EntityListResponse>(
    `/entities${query ? `?${query}` : ''}`,
    CACHE_CONFIG.userScoped
  );
}

/**
 * Fetch single entity by ID.
 * User-scoped: entity access is filtered by org/project permissions.
 */
export async function fetchEntity(id: string): Promise<Entity> {
  return serverFetch<Entity>(`/entities/${id}`, CACHE_CONFIG.userScoped);
}

/**
 * Fetch search results.
 * No caching - search is user-initiated and should be fresh.
 */
export async function fetchSearchResults(params: {
  query: string;
  types?: string[];
  language?: string;
  category?: string;
  source?: string;
  source_id?: string;
  source_name?: string;
  limit?: number;
  include_content?: boolean;
  include_documents?: boolean;
  include_graph?: boolean;
  include_raw_memory?: boolean;
  memory_scope?: MemoryScope;
  scope_key?: string;
  participants?: string[];
  labels?: string[];
  thread_id?: string;
  occurred_after?: string;
  occurred_before?: string;
}): Promise<SearchResponse> {
  return serverFetch<SearchResponse>('/search', {
    method: 'POST',
    body: JSON.stringify(params),
    ...CACHE_CONFIG.realtime,
  });
}

/**
 * Fetch projects list.
 * User-scoped: projects are filtered by org membership.
 */
/**
 * Seeds the one shared project list query, so it carries every project
 * (archived ones included) and the client filters views from it.
 */
export async function fetchProjects(): Promise<TaskListResponse> {
  return serverFetch<TaskListResponse>('/search/explore', {
    method: 'POST',
    body: JSON.stringify({
      mode: 'list',
      types: ['project'],
      limit: 100,
      include_archived: true,
    }),
    ...CACHE_CONFIG.userScoped,
  });
}

/**
 * Fetch lean project summaries for the projects page.
 * User-scoped: summaries are filtered by org access.
 */
export async function fetchProjectSummaries(): Promise<ProjectSummariesResponse> {
  return serverFetch<ProjectSummariesResponse>(
    '/metrics/projects-summary',
    CACHE_CONFIG.userScoped
  );
}

// =============================================================================
// Notes on Caching
// =============================================================================

/**
 * Server-side data fetching uses 'no-store' for all user-specific data
 * to prevent cross-user cache leakage. Next.js data cache keys don't
 * automatically include cookie/auth context, so time-based caching
 * (revalidate) could serve cached data from one user to another.
 *
 * Client-side caching (React Query) handles data freshness appropriately
 * since it's per-session and doesn't share data between users.
 *
 * If you need server-side caching for performance, you would need to:
 * 1. Include user/org ID in the cache key (custom cache)
 * 2. Use a user-scoped cache store (Redis with user key prefix)
 * 3. Implement cache-per-user at the CDN/edge level
 */
