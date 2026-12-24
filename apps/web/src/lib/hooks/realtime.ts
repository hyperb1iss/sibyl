'use client';

import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';

import type { SourceImportStatusResponse } from '../api/memory';
import { type ConnectionStatus, wsClient } from '../websocket';
import { createSettledInvalidationScheduler, netQueriesForPost } from './net';
import { queryKeys } from './query-keys';
import { createInvalidationScheduler, type Invalidator, invalidateByEntityType } from './shared';
import type { CrawlProgressData } from './sources';

/** How long saves gather before the map asks for them. */
const MAP_REFETCH_DELAY_MS = 2000;

export function useWebSocketStatus(enabled = true): ConnectionStatus {
  const [status, setStatus] = useState<ConnectionStatus>(wsClient.status);

  useEffect(() => {
    if (!enabled) {
      return;
    }

    setStatus(wsClient.status);
    return wsClient.on('connection_status', data => {
      setStatus(data.status);
    });
  }, [enabled]);

  return status;
}

export function useRealtimeUpdates(isAuthenticated?: boolean) {
  const queryClient = useQueryClient();

  useEffect(() => {
    if (isAuthenticated === undefined) {
      return;
    }

    // Only connect when authenticated
    if (!isAuthenticated) {
      wsClient.disconnect();
      return;
    }

    wsClient.connect();

    // Every broadcast in the org lands here, so invalidations are coalesced
    // per query key: a burst of events becomes one trailing refetch.
    const scheduler = createInvalidationScheduler(queryClient);
    // The map is one big answer that every save changes. A busy team would
    // cancel its refetch over and over, so that one is left to finish.
    const mapScheduler = createSettledInvalidationScheduler(queryClient, MAP_REFETCH_DELAY_MS);
    const invalidate: Invalidator = queryKey =>
      (queryKey[0] === queryKeys.graph.all[0] ? mapScheduler : scheduler).schedule(queryKey);
    const netScheduler = createSettledInvalidationScheduler(queryClient);

    // Entity created - smart invalidation based on entity type
    const unsubCreate = wsClient.on('entity_created', data => {
      invalidateByEntityType(invalidate, data.entity_type, data.id, { includeStats: true });
    });

    const unsubPending = wsClient.on('entity_pending', data => {
      invalidateByEntityType(invalidate, data.entity_type, data.id, { includeStats: true });
    });

    // Entity updated - smart invalidation based on entity type
    const unsubUpdate = wsClient.on('entity_updated', data => {
      // Also invalidate related entities explorer
      invalidate(queryKeys.explore.related(data.id));
      invalidateByEntityType(invalidate, data.entity_type, data.id);
    });

    // Entity deleted - remove from cache + smart invalidation
    const unsubDelete = wsClient.on('entity_deleted', data => {
      // Remove from cache before invalidation
      queryClient.removeQueries({ queryKey: queryKeys.entities.detail(data.id) });
      queryClient.removeQueries({ queryKey: queryKeys.tasks.detail(data.id) });
      queryClient.removeQueries({ queryKey: queryKeys.projects.detail(data.id) });
      queryClient.removeQueries({ queryKey: queryKeys.sources.detail(data.id) });
      invalidateByEntityType(invalidate, data.entity_type, data.id, {
        includeStats: true,
        deleted: true,
      });
    });

    // Health update
    const unsubHealth = wsClient.on('health_update', () => {
      invalidate(queryKeys.admin.health);
    });

    // Search complete (if backend sends it)
    const unsubSearch = wsClient.on('search_complete', () => {
      invalidate(queryKeys.search.all);
    });

    const unsubGraphUpdated = wsClient.on('graph_updated', data => {
      invalidate(queryKeys.graph.all);
      if ((data.new_entities_created ?? 0) > 0) {
        invalidate(queryKeys.entities.all);
        invalidate(queryKeys.admin.stats);
      }
    });

    // Permission changed - refresh auth data
    const refreshAccess = () => {
      // Invalidate auth/me to refresh current user's permissions
      invalidate(queryKeys.auth.me);
      // Also invalidate org data in case role affects what's visible
      invalidate(queryKeys.orgs.list);
      // Team activity lists members and counts only what the caller can read,
      // so a membership or role change reshapes it. So does the map.
      invalidate(queryKeys.activity.all);
      invalidate(queryKeys.graph.all);
    };
    const unsubPermission = wsClient.on('permission_changed', refreshAccess);
    // A refused socket says the same about this person. When their session is
    // what ended, asking who is signed in is what takes them to the login page.
    const unsubRefused = wsClient.on('access_refused', refreshAccess);

    // Crawl started - refresh source to show crawling status
    const unsubCrawlStarted = wsClient.on('crawl_started', data => {
      invalidate(queryKeys.sources.detail(data.source_id));
      invalidate(queryKeys.sources.all);
    });

    // Crawl progress - update in real-time with merged data
    const unsubCrawlProgress = wsClient.on('crawl_progress', data => {
      const { source_id, documents_stored } = data;

      // Merge new progress with existing (we get page-level and doc-level events)
      const existing = queryClient.getQueryData<CrawlProgressData>(['crawl_progress', source_id]);
      const merged: CrawlProgressData = {
        ...existing,
        source_id,
        pages_crawled: data.pages_crawled ?? existing?.pages_crawled ?? 0,
        max_pages: data.max_pages ?? existing?.max_pages ?? 0,
        current_url: data.current_url ?? existing?.current_url ?? '',
        percentage: data.percentage ?? existing?.percentage ?? 0,
        documents_crawled: data.documents_crawled ?? existing?.documents_crawled,
        documents_stored: documents_stored ?? existing?.documents_stored,
        chunks_created: data.chunks_created ?? existing?.chunks_created,
        chunks_added: data.chunks_added ?? existing?.chunks_added,
        errors: data.errors ?? existing?.errors,
      };
      queryClient.setQueryData(['crawl_progress', source_id], merged);

      // Also update source's document_count in cache for real-time display
      if (documents_stored !== undefined) {
        // Update source list cache
        queryClient.setQueryData(
          queryKeys.sources.list,
          (
            old: { entities: Array<{ id: string; metadata: Record<string, unknown> }> } | undefined
          ) => {
            if (!old?.entities) return old;
            return {
              ...old,
              entities: old.entities.map(s =>
                s.id === source_id
                  ? { ...s, metadata: { ...s.metadata, document_count: documents_stored } }
                  : s
              ),
            };
          }
        );

        // Also update source detail cache (for source detail page)
        queryClient.setQueryData(
          queryKeys.sources.detail(source_id),
          (old: { document_count?: number } | undefined) => {
            if (!old) return old;
            return { ...old, document_count: documents_stored };
          }
        );
      }
    });

    // Crawl complete - refresh source and documents
    const unsubCrawlComplete = wsClient.on('crawl_complete', data => {
      // Clear the progress data
      queryClient.removeQueries({ queryKey: ['crawl_progress', data.source_id] });
      // Refresh source detail and list
      invalidate(queryKeys.sources.detail(data.source_id));
      invalidate(queryKeys.sources.all);
      // Refresh any documents/pages for this source
      invalidate(queryKeys.rag.pages(data.source_id));
    });

    const unsubCrawlSyncComplete = wsClient.on('crawl_sync_complete', data => {
      invalidate(queryKeys.sources.detail(data.source_id));
      invalidate(queryKeys.sources.all);
      invalidate(queryKeys.rag.pages(data.source_id));
    });

    const refreshBackupQueries = (backupId: string, jobId?: string) => {
      invalidate(queryKeys.backups.all);
      invalidate(queryKeys.jobs.all);
      invalidate(queryKeys.backups.detail(backupId));
      if (jobId) {
        invalidate(queryKeys.backups.jobStatus(jobId));
      }
    };

    const unsubBackupStarted = wsClient.on('backup_started', data => {
      refreshBackupQueries(data.backup_id, data.job_id);
    });

    const unsubBackupComplete = wsClient.on('backup_complete', data => {
      refreshBackupQueries(data.backup_id, data.job_id);
    });

    const unsubBackupFailed = wsClient.on('backup_failed', data => {
      refreshBackupQueries(data.backup_id, data.job_id);
    });

    const refreshTaskNotes = (taskId: string) => {
      invalidate(queryKeys.tasks.notes(taskId));
      invalidate(queryKeys.tasks.detail(taskId));
    };

    const unsubNotePending = wsClient.on('note_pending', data => {
      refreshTaskNotes(data.task_id);
    });

    const unsubNoteCreated = wsClient.on('note_created', data => {
      refreshTaskNotes(data.task_id);
      // A task note is a member's activity.
      invalidate(queryKeys.activity.all);
    });

    const unsubSourceImportUpdated = wsClient.on('source_import_updated', data => {
      queryClient.setQueryData<SourceImportStatusResponse>(
        queryKeys.memory.sourceImport(data.import_id),
        known => known && { ...known, ...data }
      );
      if (['paused', 'completed', 'failed', 'canceled'].includes(data.status)) {
        invalidate(queryKeys.memory.all);
        invalidate(queryKeys.rawCaptures.all);
      }
    });

    const unsubRawCaptureChanged = wsClient.on('raw_capture_changed', data => {
      invalidate(queryKeys.rawCaptures.all);
      invalidate(queryKeys.activity.all);
      for (const rawMemoryId of data.raw_memory_ids) {
        invalidate(queryKeys.rawCaptures.detail(rawMemoryId));
      }
    });

    // A post carries no body; refetch what it touched once it has settled.
    const unsubNetMessagePosted = wsClient.on('net_message_posted', data => {
      for (const queryKey of netQueriesForPost(data.channel, data.thread)) {
        netScheduler.schedule(queryKey);
      }
    });

    // Cleanup on unmount
    return () => {
      unsubCreate();
      unsubPending();
      unsubUpdate();
      unsubDelete();
      unsubHealth();
      unsubSearch();
      unsubGraphUpdated();
      unsubPermission();
      unsubRefused();
      unsubCrawlStarted();
      unsubCrawlProgress();
      unsubCrawlComplete();
      unsubCrawlSyncComplete();
      unsubBackupStarted();
      unsubBackupComplete();
      unsubBackupFailed();
      unsubNotePending();
      unsubNoteCreated();
      unsubSourceImportUpdated();
      unsubRawCaptureChanged();
      unsubNetMessagePosted();
      scheduler.cancel();
      netScheduler.cancel();
      mapScheduler.cancel();
      wsClient.disconnect();
    };
  }, [queryClient, isAuthenticated]);
}
