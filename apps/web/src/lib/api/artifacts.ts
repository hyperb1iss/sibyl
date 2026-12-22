import { fetchApi, type RequestOptions } from './transport';

export type ArtifactVisibility = 'private' | 'org';

export interface ArtifactRevision {
  artifact_id: string;
  revision: number;
  title: string;
  visibility: ArtifactVisibility;
  sha256: string;
  content: string;
  author_id: string;
}

export interface CreateArtifactRequest {
  title: string;
  content: string;
  visibility?: ArtifactVisibility;
  artifact_id?: string;
  expected_revision?: number;
}

export function isVisibleTo(snapshot: ArtifactRevision, userId: string) {
  return snapshot.visibility === 'org' || snapshot.author_id === userId;
}

function revisionPath(artifactId: string, revision: number) {
  return `/artifacts/${encodeURIComponent(artifactId)}/${revision}`;
}

export const artifactsApi = {
  create: (data: CreateArtifactRequest) =>
    fetchApi<ArtifactRevision>('/artifacts', {
      method: 'POST',
      cache: 'no-store',
      body: JSON.stringify({ ...data, visibility: data.visibility ?? 'private' }),
    }),

  get: async (artifactId: string, revision: number, options?: RequestOptions) => {
    const snapshot = await fetchApi<ArtifactRevision>(revisionPath(artifactId, revision), {
      cache: 'no-store',
      signal: options?.signal,
    });
    if (snapshot.artifact_id !== artifactId.toLowerCase() || snapshot.revision !== revision) {
      throw new Error('Artifact revision unavailable');
    }
    return snapshot;
  },

  setVisibility: (artifactId: string, revision: number, visibility: ArtifactVisibility) =>
    fetchApi<ArtifactRevision>(revisionPath(artifactId, revision), {
      method: 'PATCH',
      cache: 'no-store',
      body: JSON.stringify({ visibility }),
    }),
};
