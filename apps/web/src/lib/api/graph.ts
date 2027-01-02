import { fetchApi, type RequestOptions } from './transport';

export interface RelatedEntitySummary {
  id: string;
  name: string;
  entity_type: string;
  relationship: string;
  direction: 'outgoing' | 'incoming';
}

export interface Entity {
  id: string;
  entity_type: string;
  name: string;
  description: string;
  content: string;
  category: string | null;
  languages: string[];
  tags: string[];
  metadata: Record<string, unknown>;
  source_file: string | null;
  created_at: string | null;
  updated_at: string | null;
  related?: RelatedEntitySummary[] | null;
}

export interface EntityGetParams {
  include_summary?: boolean;
  related_limit?: number;
}

export interface EntityCreate {
  name: string;
  description?: string;
  content?: string;
  entity_type?: string;
  category?: string;
  languages?: string[];
  tags?: string[];
  metadata?: Record<string, unknown>;
}

export interface EntityUpdate {
  name?: string;
  description?: string;
  content?: string;
  category?: string;
  languages?: string[];
  tags?: string[];
  metadata?: Record<string, unknown>;
}

export interface EntityListResponse {
  entities: Entity[];
  total: number;
  page: number;
  page_size: number;
  has_more: boolean;
}

/**
 * The whole graph a reader can see, one array per column. The columns of an
 * item share a position; a project or person is an index into its list, or -1.
 */
export interface GraphMap {
  ids: string[];
  names: string[];
  kinds: string[];
  kind: number[];
  projects: { id: string; name: string }[];
  project: number[];
  people: { id: string; name: string }[];
  person: number[];
  /** When each was saved, in seconds. */
  born: number[];
  /** How often agents have recalled each. */
  recalled: number[];
  /** Pairs of positions, flattened: from, to, from, to. */
  links: number[];
}

export const entitiesApi = {
  list: (
    params?: {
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
    },
    options?: RequestOptions
  ) => {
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
    return fetchApi<EntityListResponse>(`/entities${query ? `?${query}` : ''}`, {
      signal: options?.signal,
    });
  },

  get: (id: string, params?: EntityGetParams, options?: RequestOptions) => {
    const searchParams = new URLSearchParams();
    if (params?.include_summary === false) searchParams.set('include_summary', 'false');
    if (params?.related_limit !== undefined) {
      searchParams.set('related_limit', params.related_limit.toString());
    }
    const query = searchParams.toString();
    return fetchApi<Entity>(`/entities/${id}${query ? `?${query}` : ''}`, {
      signal: options?.signal,
    });
  },

  create: (entity: EntityCreate) =>
    fetchApi<Entity>('/entities', {
      method: 'POST',
      body: JSON.stringify(entity),
    }),

  update: (id: string, updates: EntityUpdate) =>
    fetchApi<Entity>(`/entities/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(updates),
    }),

  delete: (id: string) =>
    fetchApi<void>(`/entities/${id}`, {
      method: 'DELETE',
    }),
};

export const graphApi = {
  map: (options?: RequestOptions) => fetchApi<GraphMap>('/graph/map', { signal: options?.signal }),
};
