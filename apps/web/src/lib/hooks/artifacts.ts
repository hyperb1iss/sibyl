'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { type ArtifactVisibility, artifactsApi } from '../api/artifacts';
import type { AuthMeResponse } from '../api/auth';
import { queryKeys } from './query-keys';

export function useArtifact(id: string, revision: number, me: AuthMeResponse) {
  const client = useQueryClient();
  const queryKey = queryKeys.artifacts.revision(
    id,
    revision,
    me.user.id,
    me.organization?.id ?? null
  );
  const snapshot = useQuery({
    queryKey,
    queryFn: ({ signal }) => artifactsApi.get(id, revision, { signal }),
    // Access can change without a new revision. Never carry a previous answer across reads.
    placeholderData: undefined,
    gcTime: 0,
    staleTime: 0,
    retry: false,
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
  });
  const visibility = useMutation({
    gcTime: 0,
    networkMode: 'always',
    mutationFn: async (value: ArtifactVisibility) => {
      try {
        await artifactsApi.setVisibility(id, revision, value);
      } catch {
        // The global mutation toast displays the thrown message verbatim.
        throw new Error('Could not change visibility. Check your access and try again.');
      }
    },
    onSettled: () => client.invalidateQueries({ queryKey }),
  });

  return { snapshot, visibility };
}
