import { fetchApi, type RequestOptions } from './transport';

export interface ContinuityReason {
  reason_id: string;
  why: string;
  until: string;
  beneficiary: string;
  evidence_url: string | null;
  settled_revision: string | null;
}

export interface ContinuityBrief {
  project_id: string;
  subject: string;
  revision: string;
  sources: string[];
  reasons: ContinuityReason[];
}

export interface ContinuityPage {
  subjects: ContinuityBrief[];
  next_after?: string | null;
}

export const continuityApi = {
  subjects(projectId: string, source: string, after: string, options?: RequestOptions) {
    const query = new URLSearchParams({ project_id: projectId });
    if (source) query.set('source_url', source);
    if (after) query.set('after', after);
    return fetchApi<ContinuityPage>(`/continuity/subjects?${query}`, { signal: options?.signal });
  },

  brief(projectId: string, subject: string, options?: RequestOptions) {
    const query = new URLSearchParams({ project_id: projectId, subject });
    return fetchApi<ContinuityBrief>(`/continuity/brief?${query}`, { signal: options?.signal });
  },
};
