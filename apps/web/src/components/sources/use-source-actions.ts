'use client';

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useState } from 'react';
import { toast } from 'sonner';
import { failureReason } from '@/lib/api/failure-reason';
import { sourcesApi } from '@/lib/api/sources';
import { useCancelCrawl, useCreateSource, useDeleteSource, useSyncSource } from '@/lib/hooks';
import { queryKeys } from '@/lib/hooks/query-keys';
import { wsClient } from '@/lib/websocket';

export type NewSource = Parameters<ReturnType<typeof useCreateSource>['mutateAsync']>[0];

/** Everything that can be done to a source, and which ones are being read right now. */
export function useSourceActions() {
  const createSource = useCreateSource();
  const deleteSource = useDeleteSource();
  const queryClient = useQueryClient();
  const crawlSource = useMutation({
    mutationFn: ({ id, maxDepth }: { id: string; maxDepth?: number }) =>
      sourcesApi.crawl(id, { maxDepth }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.sources.all }),
  });
  const syncSource = useSyncSource();
  const cancelCrawl = useCancelCrawl();
  const [started, setStarted] = useState<ReadonlySet<string>>(new Set());

  const mark = useCallback((id: string, reading: boolean) => {
    setStarted(previous => {
      if (previous.has(id) === reading) return previous;
      const next = new Set(previous);
      if (reading) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);

  useEffect(() => {
    const offComplete = wsClient.on('crawl_complete', data => {
      if (data.source_id) mark(data.source_id, false);
    });
    const offStarted = wsClient.on('crawl_started', data => {
      if (data.source_id) mark(data.source_id, true);
    });
    return () => {
      offComplete();
      offStarted();
    };
  }, [mark]);

  const read = async (id: string, name: string, maxDepth?: number) => {
    mark(id, true);
    try {
      const result = await crawlSource.mutateAsync({ id, maxDepth });
      toast.success(
        result?.status === 'already_running' ? `${name} is being read already` : `Reading ${name}`
      );
    } catch (error) {
      mark(id, false);
      toast.error(`Sibyl could not start reading ${name}`, { description: failureReason(error) });
    }
  };

  /** Adds a source and starts reading it. Throws only when it was not added. */
  const add = async (source: NewSource) => {
    const created = await createSource.mutateAsync(source);
    if (created?.id) await read(created.id, source.name, source.crawl_depth);
  };

  const stop = async (id: string, name: string) => {
    try {
      await cancelCrawl.mutateAsync(id);
      mark(id, false);
      toast.success(`Stopped reading ${name}`);
    } catch (error) {
      toast.error(`Sibyl could not stop reading ${name}`, { description: failureReason(error) });
    }
  };

  const recount = async (id: string, name: string) => {
    try {
      await syncSource.mutateAsync(id);
      mark(id, false);
      toast.success(`Counted ${name} again`);
    } catch (error) {
      toast.error(`Sibyl could not count ${name}`, { description: failureReason(error) });
    }
  };

  const remove = async (id: string, name: string): Promise<boolean> => {
    try {
      await deleteSource.mutateAsync(id);
      toast.success(`Deleted ${name}`);
      return true;
    } catch (error) {
      toast.error(`${name} did not delete`, { description: failureReason(error) });
      return false;
    }
  };

  return { started, add, read, stop, recount, remove, removing: deleteSource.isPending };
}
