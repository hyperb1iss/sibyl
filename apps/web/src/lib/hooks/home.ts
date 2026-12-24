'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { homeApi } from '../api/home';
import { queryKeys } from './query-keys';

const LOOK_AGAIN_MS = 5 * 60_000;

/**
 * The home Sibyl laid out for this person. The page shows the saved one at
 * once and asks for a fresh one behind it. A different answer waits in `next`
 * until they take it, so nothing moves under somebody who is reading.
 */
export function useHome() {
  const queryClient = useQueryClient();
  const saved = useQuery({
    queryKey: queryKeys.home.saved,
    queryFn: homeApi.read,
    staleTime: Infinity,
  });
  const fresh = useQuery({
    queryKey: queryKeys.home.fresh,
    queryFn: () => homeApi.layOut(),
    enabled: saved.isSuccess,
    staleTime: LOOK_AGAIN_MS,
    refetchInterval: LOOK_AGAIN_MS,
    retry: false,
  });
  const change = useMutation({
    mutationFn: homeApi.layOut,
    // An answer still on its way was asked for before this.
    onMutate: () => queryClient.cancelQueries({ queryKey: queryKeys.home.fresh }),
    // They asked for this one, so it shows right away.
    onSuccess: home => {
      queryClient.setQueryData(queryKeys.home.saved, home);
      queryClient.setQueryData(queryKeys.home.fresh, home);
    },
  });
  const next =
    fresh.data?.layout &&
    JSON.stringify(fresh.data.layout) !== JSON.stringify(saved.data?.layout ?? null)
      ? fresh.data
      : null;
  return {
    home: saved.data,
    next,
    takeNext: () => next && queryClient.setQueryData(queryKeys.home.saved, next),
    change,
  };
}
