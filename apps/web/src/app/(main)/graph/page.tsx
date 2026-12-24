'use client';

import Link from 'next/link';
import { Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { GraphCanvas } from '@/components/graph/graph-canvas';
import { GraphEntityDetails } from '@/components/graph/graph-entity-details';
import { graphHeadline } from '@/components/graph/graph-format';
import {
  GRAPH_PAGE,
  GraphMapSkeleton,
  GraphPageSkeleton,
} from '@/components/graph/graph-page-skeleton';
import { GraphToolbar, KindFilter } from '@/components/graph/graph-toolbar';
import type { KnowledgeGraphRef } from '@/components/graph/graph-types';
import { useGraphPageState } from '@/components/graph/use-graph-page-state';
import { useCaptureMemory } from '@/components/layout/capture-memory-context';
import { Button } from '@/components/ui/button';
import { failureReason } from '@/lib/api/failure-reason';
import { useMediaQuery } from '@/lib/hooks';
import { useTheme } from '@/lib/theme';

export type { KnowledgeGraphRef } from '@/components/graph/graph-types';

/** How much of the window's height the memory sheet takes on a phone. */
const SHEET_SHARE = 0.56;
/** A map that takes longer than this says so, and offers somewhere to go meanwhile. */
const SLOW_AFTER_MS = 6000;

/** Turns true once `waiting` has lasted long enough to deserve a word. */
function useSlow(waiting: boolean): boolean {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    if (!waiting) {
      setSlow(false);
      return;
    }
    const timer = setTimeout(() => setSlow(true), SLOW_AFTER_MS);
    return () => clearTimeout(timer);
  }, [waiting]);
  return slow;
}

function GraphPageContent() {
  const { theme } = useTheme();
  const { openCaptureMemory } = useCaptureMemory();
  const isMobile = useMediaQuery('(max-width: 767px)');
  const graphRef = useRef<KnowledgeGraphRef>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const graph = useGraphPageState();
  const slow = useSlow(graph.isLoading);
  const { selectedNodeId, closeNodeDetails, clearCluster, handleClusterClick } = graph;

  useEffect(() => {
    const handleFullscreenChange = () => setIsFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener('fullscreenchange', handleFullscreenChange);
    return () => document.removeEventListener('fullscreenchange', handleFullscreenChange);
  }, []);

  useEffect(() => {
    if (!selectedNodeId) return;
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented) closeNodeDetails();
    };
    document.addEventListener('keydown', handleKey);
    return () => document.removeEventListener('keydown', handleKey);
  }, [selectedNodeId, closeNodeDetails]);

  const handleJumpToLevel = useCallback(
    (level: 'domains' | 'entities') => {
      // The whole map means every area folded: one the reader left open would
      // otherwise stay open underneath it.
      if (level === 'domains') clearCluster();
      graphRef.current?.zoomToLevel(level);
    },
    [clearCluster]
  );

  const handleSelectArea = useCallback(
    (areaId: string | null) => {
      if (areaId) graphRef.current?.flyToArea(areaId);
      handleClusterClick(areaId);
    },
    [handleClusterClick]
  );

  const toggleFullscreen = useCallback(() => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void containerRef.current?.requestFullscreen();
  }, []);

  const total = graph.data?.total_nodes ?? 0;
  const isEmpty = !graph.isLoading && graph.graphData.nodes.length === 0;
  const isFiltered = graph.focusProjects || graph.selectedTypes.length > 0;

  return (
    <div ref={containerRef} className={`${GRAPH_PAGE} ${isFullscreen ? 'bg-sc-bg-dark p-6' : ''}`}>
      {graph.isLoading ? (
        <h1 className="text-display">{slow ? 'still drawing it…' : 'drawing it…'}</h1>
      ) : (
        <h1 className="text-display break-words">
          {graph.graphError && isEmpty
            ? "the graph didn't load."
            : isEmpty
              ? isFiltered
                ? 'nothing like that here.'
                : 'nothing to draw yet.'
              : graphHeadline({
                  nodes: total,
                  edges: graph.data?.total_edges ?? 0,
                  areas: graph.areas.length,
                  searchTerm: graph.searchTerm,
                  types: graph.selectedTypes,
                  matches: graph.matchCount,
                  isSample: graph.isSample,
                })}
        </h1>
      )}

      <div className="flex min-h-0 flex-1 gap-1">
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <section aria-label="Map" className="relative min-h-0 flex-1 overflow-hidden">
            {graph.isLoading ? (
              <div className="flex h-full flex-col">
                {slow && (
                  <p role="status" className="max-w-[34em] text-lg text-sc-fg-muted">
                    There's a lot to lay out.{' '}
                    <Link
                      href="/entities"
                      className="text-sc-fg-primary underline underline-offset-4"
                    >
                      Browse your memory
                    </Link>{' '}
                    in the meantime.
                  </p>
                )}
                <GraphMapSkeleton />
              </div>
            ) : isEmpty ? (
              <div className="max-w-[34em] text-lg">
                <p>
                  {graph.graphError
                    ? failureReason(graph.graphError)
                    : isFiltered
                      ? 'Take a filter off to see the rest.'
                      : 'Every memory, task and project lands here as a hexagon, with a line to whatever it is about.'}
                </p>
                {graph.graphError ? (
                  <Button size="lg" className="mt-5" onClick={() => void graph.retry()}>
                    try again
                  </Button>
                ) : (
                  !isFiltered && (
                    <Button size="lg" className="mt-5" onClick={() => openCaptureMemory('graph')}>
                      save a memory
                    </Button>
                  )
                )}
              </div>
            ) : (
              <GraphCanvas
                ref={graphRef}
                graphData={graph.graphData}
                graphRenderKey={graph.graphRenderKey}
                openAreaLabels={graph.expandedClusterLabels}
                zoomBounds={graph.zoomBounds}
                onViewportChange={graph.handleViewportChange}
                selectedNodeId={selectedNodeId}
                selectedHostId={graph.selectedHostId}
                searching={graph.searchTerm.trim() !== '' || graph.selectedTypes.length > 0}
                types={graph.selectedTypes}
                focus={graph.focus}
                coveredBottom={
                  isMobile && selectedNodeId ? Math.round(window.innerHeight * SHEET_SHARE) : 0
                }
                theme={theme}
                onNodeClick={graph.handleNodeClick}
              />
            )}
          </section>
          <GraphToolbar
            zoomLevel={graph.zoomLevel}
            onJumpToLevel={handleJumpToLevel}
            onZoomIn={() => graphRef.current?.zoomIn()}
            onZoomOut={() => graphRef.current?.zoomOut()}
            isFullscreen={isFullscreen}
            onToggleFullscreen={toggleFullscreen}
            searchTerm={graph.searchTerm}
            onSearchChange={graph.setSearchTerm}
            onSearchSubmit={graph.revealNextMatch}
            areas={graph.areas}
            selectedArea={graph.selectedCluster}
            onSelectArea={handleSelectArea}
            kinds={graph.kinds}
            kindsBeside={!selectedNodeId}
            selectedTypes={graph.selectedTypes}
            onTypesChange={graph.setSelectedTypes}
            includeShared={graph.includeShared}
            onIncludeSharedChange={graph.setIncludeShared}
            sharedLabel={graph.sharedProjectLabel}
            sharedAvailable={graph.canToggleShared}
            focusProjects={graph.focusProjects}
            onFocusProjectsChange={graph.setFocusProjects}
            focusedProjectCount={graph.focusedProjectCount}
            focusAvailable={graph.canToggleFocus}
          />
        </div>

        {selectedNodeId ? (
          <GraphEntityDetails
            entityId={selectedNodeId}
            inGraph={graph.selectedInGraph}
            isMobile={isMobile}
            onClose={closeNodeDetails}
            onSelect={graph.reveal}
            relatedEntities={graph.selectedNodeRelated}
          />
        ) : (
          graph.kinds.length > 0 && (
            <section aria-label="Kinds" className="hidden min-h-0 w-52 shrink-0 lg:flex">
              <KindFilter
                kinds={graph.kinds}
                selectedTypes={graph.selectedTypes}
                onTypesChange={graph.setSelectedTypes}
                className="flex-1"
              />
            </section>
          )
        )}
      </div>
    </div>
  );
}

export default function GraphPage() {
  return (
    <Suspense fallback={<GraphPageSkeleton />}>
      <GraphPageContent />
    </Suspense>
  );
}
