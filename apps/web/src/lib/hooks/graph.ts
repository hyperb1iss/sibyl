'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import type { Entity, EntityCreate, EntityListResponse, EntityUpdate } from '../api/graph';
import { entitiesApi, graphApi } from '../api/graph';
import { TIMING } from '../constants/app';
import { queryKeys } from './query-keys';
import { invalidateByEntityType, queryClientInvalidator } from './shared';

export function useEntities(
  params?: Parameters<typeof entitiesApi.list>[0],
  initialData?: EntityListResponse
) {
  return useQuery({
    queryKey: queryKeys.entities.list(params),
    queryFn: ({ signal }) => entitiesApi.list(params, { signal }),
    initialData,
    staleTime: TIMING.STALE_TIME,
    placeholderData: previousData => previousData,
  });
}

export function useEntity(
  id: string,
  initialData?: Entity,
  params?: Parameters<typeof entitiesApi.get>[1]
) {
  return useQuery({
    queryKey: queryKeys.entities.detail(id, params),
    queryFn: ({ signal }) => entitiesApi.get(id, params, { signal }),
    enabled: !!id,
    initialData,
  });
}

export function useCreateEntity() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (entity: EntityCreate) => entitiesApi.create(entity),
    onSuccess: (data, variables) => {
      // Use entity type from response (most accurate) or input
      const entityType = data.entity_type || variables.entity_type;
      invalidateByEntityType(queryClientInvalidator(queryClient), entityType, data.id, {
        includeStats: true,
      });
    },
  });
}

export function useUpdateEntity() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ id, updates }: { id: string; updates: EntityUpdate }) =>
      entitiesApi.update(id, updates),
    onSuccess: (data, { id }) => {
      // Use entity type from response
      invalidateByEntityType(queryClientInvalidator(queryClient), data.entity_type, id);
    },
  });
}

export function useDeleteEntity() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ id }: { id: string; entityType: string }) => entitiesApi.delete(id),
    onSuccess: (_data, { id, entityType }) => {
      invalidateByEntityType(queryClientInvalidator(queryClient), entityType, id, {
        includeStats: true,
        deleted: true,
      });
    },
  });
}

/** Everything on the graph page's map, in one answer. */
export function useGraphMap() {
  return useQuery({
    queryKey: queryKeys.graph.map,
    queryFn: ({ signal }) => graphApi.map({ signal }),
    staleTime: 5 * 60 * 1000,
    // The server draws it again after every save, which takes a while when there is
    // a lot in it. Kept for as long as the tab is open, it shows at once.
    gcTime: Number.POSITIVE_INFINITY,
  });
}
