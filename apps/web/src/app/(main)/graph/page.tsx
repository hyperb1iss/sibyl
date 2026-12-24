'use client';

import Link from 'next/link';
import {
  type KeyboardEvent,
  type RefObject,
  Suspense,
  useCallback,
  useEffect,
  useEffectEvent,
  useId,
  useMemo,
  useRef,
  useState,
} from 'react';
import { flushSync } from 'react-dom';
import { GraphEntityDetails } from '@/components/graph/graph-entity-details';
import {
  GRAPH_INSET,
  GRAPH_PAGE,
  GraphMapSkeleton,
  GraphPageSkeleton,
} from '@/components/graph/graph-page-skeleton';
import { mapWords } from '@/components/graph/graph-words';
import { MapBar } from '@/components/graph/map-bar';
import { MapKinds } from '@/components/graph/map-kinds';
import { MapNews } from '@/components/graph/map-news';
import { MapTip } from '@/components/graph/map-tip';
import { useGraphPage } from '@/components/graph/use-graph-page';
import { useHive } from '@/components/graph/use-hive';
import { useCaptureMemory } from '@/components/layout/capture-memory-context';
import { Button } from '@/components/ui/button';
import { failureReason } from '@/lib/api/failure-reason';
import { useMediaQuery } from '@/lib/hooks';
import { useProjectContext } from '@/lib/project-context';
import { useTheme } from '@/lib/theme';

/** From this many letters a headline is set smaller, to stay on its line. */
const LONG_HEADLINE = 18;
const HEADLINE_ACTION =
  'pointer-events-auto flex min-h-11 items-center font-semibold underline underline-offset-4 hover:text-sc-cyan';
/** How much of the window's height the memory sheet takes on a phone. */
const SHEET_SHARE = 0.56;
/** A map that takes longer than this says so, and offers somewhere to go meanwhile. */
const SLOW_AFTER_MS = 6000;

const WAYS: Record<string, { x: number; y: number }> = {
  ArrowLeft: { x: -1, y: 0 },
  ArrowRight: { x: 1, y: 0 },
  ArrowUp: { x: 0, y: -1 },
  ArrowDown: { x: 0, y: 1 },
};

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
  const { selectedProjects, scopeReady } = useProjectContext();
  const isPhone = useMediaQuery('(max-width: 767px)');
  const isWide = useMediaQuery('(min-width: 1024px)');
  const still = useMediaQuery('(prefers-reduced-motion: reduce)');
  const page = useRef<HTMLDivElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const headline = useRef<HTMLDivElement>(null);
  const controls = useRef<HTMLDivElement>(null);
  const legend = useRef<HTMLElement>(null);
  const kindsButton = useRef<HTMLButtonElement>(null);
  const kindsId = useId();
  const [kindsOpen, setKindsOpen] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const graph = useGraphPage(selectedProjects);
  const { data, selectedId, select, setGrouping } = graph;
  const slow = useSlow(graph.isLoading);

  // The map keeps clear of what the page lays over it for good. The kinds on a
  // small screen, and news, come and go on top of it.
  const margin = useCallback(
    (open: boolean) => {
      const covered = (part: RefObject<HTMLElement | null>, side: 'offsetHeight' | 'offsetWidth') =>
        part.current?.[side] ?? 0;
      const top = covered(headline, 'offsetHeight') + (open ? 36 : 8);
      // Room for a name under the lowest group, too.
      const bottom = covered(controls, 'offsetHeight') + 68;
      if (isPhone) {
        return {
          top,
          right: 14,
          bottom: open ? window.innerHeight * SHEET_SHARE : bottom,
          left: 14,
        };
      }
      const right = open
        ? Math.min(416, window.innerWidth * 0.36) + 44
        : covered(legend, 'offsetWidth') + 72;
      return { top, right, bottom, left: 28 };
    },
    [isPhone]
  );
  const { hive, view, failed } = useHive(stage, {
    data,
    theme,
    still,
    grouping: graph.grouping,
    light: graph.light,
    hidden: graph.hidden,
    matches: graph.matches,
    selectedId,
    margin,
    onPick: select,
  });

  // Picking a project at the top of the page flies to it.
  const [project] = selectedProjects;
  const only = selectedProjects.length === 1 ? project : null;
  const settledOn = useRef<string | null | undefined>(undefined);
  const visit = useEffectEvent((id: string | null) => {
    hive?.visit(id);
    setGrouping('project');
  });
  useEffect(() => {
    // The first choice comes with the page. The ones after it are made here.
    if (!scopeReady || settledOn.current === only) return;
    if (settledOn.current !== undefined) visit(only);
    settledOn.current = only;
  }, [scopeReady, only]);

  useEffect(() => {
    const onChange = () => setIsFullscreen(document.fullscreenElement === page.current);
    document.addEventListener('fullscreenchange', onChange);
    return () => document.removeEventListener('fullscreenchange', onChange);
  }, []);

  const stepBack = useEffectEvent((event: globalThis.KeyboardEvent) => {
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    if (kindsOpen) {
      setKindsOpen(false);
      kindsButton.current?.focus();
    } else if (selectedId) select(null);
    else if (view.replay) hive?.stopReplay();
    else hive?.focus(null);
  });
  useEffect(() => {
    const onKey = (event: globalThis.KeyboardEvent) => stepBack(event);
    // On the window, so that an open menu or dialog hears it first.
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const onMapKey = (event: KeyboardEvent) => {
    if (!hive || event.metaKey || event.ctrlKey || event.altKey) return;
    if (WAYS[event.key]) hive.step(WAYS[event.key]);
    else if (event.key === 'Enter') hive.openNewest();
    else if (event.key === '+' || event.key === '=') hive.zoomBy(1.8);
    else if (event.key === '-') hive.zoomBy(1 / 1.8);
    else if (event.key === '0') hive.focus(null);
    else return;
    event.preventDefault();
  };

  const toggleReplay = () => {
    if (view.replay) {
      hive?.stopReplay();
      return;
    }
    // The map lets go of the search first: a new one would stop the replay.
    flushSync(() => {
      graph.clearSearch();
      select(null);
    });
    hive?.replay();
  };
  const toggleFullscreen = () => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void page.current?.requestFullscreen();
  };

  const related = useMemo(() => {
    if (!view.data || !view.selected) return [];
    const { ids, names, kinds, kind } = view.data;
    return view.selected.related.map(index => ({
      id: ids[index],
      name: names[index],
      entity_type: kinds[kind[index]],
    }));
  }, [view.data, view.selected]);

  const isEmpty = data !== null && data.ids.length === 0;
  const hasMap = data !== null && !isEmpty && !failed;
  const words = hasMap
    ? mapWords({
        data,
        view,
        grouping: graph.grouping,
        shown: graph.shown,
        term: graph.searched,
        projects: selectedProjects,
        kinds: graph.picked,
        matches: graph.matches?.length ?? 0,
      })
    : {
        headline: graph.isLoading
          ? slow
            ? 'still drawing it…'
            : 'drawing it…'
          : failed
            ? "this browser can't draw the map."
            : isEmpty
              ? 'nothing to draw yet.'
              : "the graph didn't load.",
        line: '',
      };
  const isNarrowed = graph.searched !== '' || graph.picked.size > 0;
  const kinds = (
    <MapKinds
      kinds={graph.kinds}
      picked={graph.picked}
      onPick={graph.setPicked}
      extra={graph.extra}
      light={graph.light}
      onLight={graph.setLight}
    />
  );

  return (
    <div ref={page} className={`${GRAPH_PAGE} ${isFullscreen ? 'h-dvh!' : ''}`}>
      <div
        ref={stage}
        role="application"
        aria-label="Map of everything saved. Arrow keys move between groups, Enter opens the newest memory in one."
        tabIndex={hasMap ? 0 : -1}
        onKeyDown={onMapKey}
        className="absolute inset-0 -outline-offset-3"
      />
      {(graph.isLoading || (hasMap && !hive)) && <GraphMapSkeleton />}

      <div className={`pointer-events-none absolute inset-x-0 top-0 ${GRAPH_INSET}`}>
        <div
          ref={headline}
          className="-ml-4 w-fit max-w-full bg-sc-bg-dark px-4 pt-4 pb-3 md:max-w-[calc(100%-18rem)] md:pt-6"
        >
          <h1
            className={`text-display line-clamp-2 pb-1 tabular-nums sm:line-clamp-1 ${words.headline.length > LONG_HEADLINE ? 'text-[clamp(1.625rem,3.4vw,3rem)]!' : 'max-sm:text-[2.375rem]!'}`}
          >
            {words.headline}
          </h1>
          {words.line && <p className="truncate text-lg text-sc-fg-muted">{words.line}</p>}
          {/* The headline changes with every move on the map, so it is said as well. */}
          <p role="status" className="sr-only">
            {view.replay ? '' : `${words.headline} ${words.line}`}
          </p>
          {hasMap && isNarrowed && (
            <button type="button" onClick={graph.clearSearch} className={HEADLINE_ACTION}>
              show everything
            </button>
          )}
          {hasMap && !isNarrowed && !view.isWhole && !view.replay && !selectedId && (
            <button
              type="button"
              onClick={() => hive?.focus(null)}
              className={`${HEADLINE_ACTION} md:hidden`}
            >
              whole map
            </button>
          )}
        </div>
        {!hasMap && (
          <div className="pointer-events-auto max-w-[34em] text-lg">
            {graph.isLoading || failed ? (
              (slow || failed) && (
                <p className="text-sc-fg-muted">
                  {failed
                    ? 'It needs WebGL, which is off or missing here. '
                    : "There's a lot to lay out. "}
                  <Link
                    href="/entities"
                    className="text-sc-fg-primary underline underline-offset-4"
                  >
                    Browse your memory
                  </Link>
                  {failed ? ' instead.' : ' in the meantime.'}
                </p>
              )
            ) : isEmpty ? (
              <>
                <p>Every memory, task and project lands here as a hexagon of its own.</p>
                <Button size="lg" className="mt-5" onClick={() => openCaptureMemory('graph')}>
                  save a memory
                </Button>
              </>
            ) : (
              <>
                <p>{failureReason(graph.error)}</p>
                <Button size="lg" className="mt-5" onClick={() => void graph.retry()}>
                  try again
                </Button>
              </>
            )}
          </div>
        )}
      </div>

      {hasMap && (
        <>
          {!selectedId && !view.replay && (
            <section
              ref={legend}
              aria-label="Kinds"
              className="absolute top-6 right-[clamp(16px,3.4vw,48px)] bottom-24 hidden w-56 overflow-y-auto lg:block"
            >
              {kinds}
            </section>
          )}
          <div
            className={`pointer-events-none absolute inset-x-0 bottom-0 flex flex-col items-start gap-2 pb-4 *:pointer-events-auto md:pb-6 ${GRAPH_INSET} ${selectedId ? 'md:right-[min(26rem,36vw)] md:pr-4' : ''}`}
          >
            {!view.replay && <MapNews data={data} hidden={graph.hidden} onOpen={select} />}
            {kindsOpen && !isWide && (
              <div
                id={kindsId}
                className="max-h-[50dvh] w-full max-w-sm overflow-y-auto bg-sc-bg-dark"
              >
                {kinds}
              </div>
            )}
            <div ref={controls} className="w-full">
              <MapBar
                grouping={graph.grouping}
                onGroup={setGrouping}
                replay={still ? null : { running: view.replay !== null, onToggle: toggleReplay }}
                term={graph.term}
                found={graph.searched ? (graph.matches?.length ?? null) : null}
                onTerm={graph.setTerm}
                onNext={graph.nextMatch}
                onZoom={factor => hive?.zoomBy(factor)}
                onWhole={() => hive?.focus(null)}
                isFullscreen={isFullscreen}
                narrow={selectedId !== null}
                onFullscreen={toggleFullscreen}
                kinds={{
                  open: kindsOpen,
                  picked: graph.picked.size,
                  onToggle: () => setKindsOpen(open => !open),
                  id: kindsId,
                  button: kindsButton,
                }}
              />
            </div>
          </div>
          {view.hovered && view.data && !isPhone && (
            <MapTip data={view.data} hovered={view.hovered} weekly={graph.grouping === 'week'} />
          )}
        </>
      )}

      {selectedId && (
        <GraphEntityDetails
          entityId={selectedId}
          inGraph={graph.isOnMap}
          isMobile={isPhone}
          onClose={() => select(null)}
          onSelect={select}
          relatedEntities={related}
        />
      )}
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
