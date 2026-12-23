'use client';

import * as d3Force from 'd3-force';
import dynamic from 'next/dynamic';
import {
  forwardRef,
  type MutableRefObject,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
} from 'react';
import type { ForceGraphMethods } from 'react-force-graph-2d';
import { GRAPH_DEFAULTS } from '@/lib/constants/graph';
import type { Theme } from '@/lib/theme';
import {
  GRAPH_PALETTES,
  type GraphMarks,
  type GraphView,
  LabelPainter,
  type OpenArea,
  paintHitArea,
  paintLinks,
  paintNodes,
  paintOpenAreas,
} from './graph-paint';
import type { GraphData, GraphFocus, GraphLink, GraphNode, KnowledgeGraphRef } from './graph-types';
import { clusterRadius, SEMANTIC_ZOOM, type Viewport, type ZoomBounds } from './semantic-zoom';

const ForceGraph2D = dynamic(() => import('react-force-graph-2d'), {
  ssr: false,
  loading: () => null,
});

/** Pixels the fitted map leaves free above and below itself. */
const FIT_ROOM = { top: 12, bottom: 48 } as const;
const MIN_ZOOM = 0.1;
const MAX_ZOOM = 10;

/**
 * Layout tuning. Bubbles are an order of magnitude larger than entity nodes,
 * so every force is per node rather than per mode: opening one domain must
 * not retune the forces on the rest of the map.
 */
const LAYOUT = {
  BUBBLE_CHARGE: -150,
  MEMBER_CHARGE: -16,
  CHARGE_REACH: 400,
  /** Gravity on bubbles, which gives repulsion something to balance against. */
  BUBBLE_GRAVITY: 0.09,
  /** Pull on an opened member toward where its bubble sat. */
  ANCHOR_GRAVITY: 0.18,
  /** Gravity on a node with no cluster, so it cannot drift off the map. */
  LOOSE_GRAVITY: 0.03,
  BUBBLE_PADDING: 18,
  MEMBER_COLLISION: 8,
  BUBBLE_LINK: 110,
  BRIDGE_LINK: 80,
  MEMBER_LINK: 22,
  BUBBLE_LINK_STRENGTH: 0.03,
} as const;

interface GraphCanvasProps {
  graphData: GraphData;
  graphRenderKey: string;
  /** Names of the areas currently showing their members. */
  openAreaLabels: ReadonlyMap<string, string>;
  /** Zooms that produce each level, derived from the bubble sizes. */
  zoomBounds: ZoomBounds;
  onViewportChange: (zoom: number, viewport: Viewport | null) => void;
  selectedNodeId: string | null;
  /** The closed area the selected memory is inside of. */
  selectedHostId: string | null;
  /** Whether the reader is looking for something, by name or by kind. */
  searching: boolean;
  types: readonly string[];
  /** A memory to bring into view. */
  focus: GraphFocus | null;
  /** Pixels at the bottom that something else sits on top of. */
  coveredBottom?: number;
  theme: Theme;
  onNodeClick: (node: GraphNode) => void;
}

/** The zoom just past where an area of this size opens. */
function openingZoom(radius: number): number {
  return (SEMANTIC_ZOOM.EXPAND_SCREEN_RADIUS / radius) * 1.15;
}

interface CameraTarget {
  k: number;
  x: number;
  y: number;
}

export const GraphCanvas = forwardRef<KnowledgeGraphRef, GraphCanvasProps>(function GraphCanvas(
  {
    graphData,
    graphRenderKey,
    openAreaLabels,
    zoomBounds,
    onViewportChange,
    selectedNodeId,
    selectedHostId,
    searching,
    types,
    focus,
    coveredBottom = 0,
    theme,
    onNodeClick,
  },
  ref
) {
  const graphRef = useRef<ForceGraphMethods | undefined>(undefined);
  const canvasWrapperRef = useRef<HTMLDivElement>(null);
  // ForceGraph2D is imported dynamically, so its instance lands well after the
  // first render. Force configuration and the opening fit both need it, and a
  // plain ref never re-runs an effect, so its arrival is state.
  const [graphReady, setGraphReady] = useState(false);
  // Camera bookkeeping for the mounted instance, reset with the render key.
  // The fit zoom frames the domain map; label thresholds are measured in
  // multiples of it so "two notches in" means the same on a sparse graph and
  // a dense one. Expansion is gated on the fit having run: before it, the
  // camera is wherever the library left it, and a cluster opened from there
  // would bloom on a map the reader has not seen yet.
  const fitZoomRef = useRef<number | null>(null);
  const fitSettledRef = useRef(false);
  // Once the reader moves the camera, no automatic fit may move it back.
  const interactedRef = useRef(false);
  const levelZoomRef = useRef(1);
  // Recent camera fits, surfaced on the wrapper for tests and automation.
  const fitLogRef = useRef<Array<{ t: number; k: number; why: string }>>([]);
  const graphDataRef = useRef(graphData);
  graphDataRef.current = graphData;
  const zoomBoundsRef = useRef(zoomBounds);
  zoomBoundsRef.current = zoomBounds;
  const attachGraph = useCallback((instance: ForceGraphMethods | null) => {
    graphRef.current = instance ?? undefined;
    setGraphReady(Boolean(instance));
  }, []);
  const [hoveredNode, setHoveredNode] = useState<string | null>(null);

  // The library sizes its canvas to the window unless told otherwise, which
  // puts the camera's centre well outside the wrapper's. Every fit, pan, and
  // viewport calculation assumes the canvas is the wrapper.
  const [canvasSize, setCanvasSize] = useState<{ width: number; height: number } | null>(null);
  useEffect(() => {
    const element = canvasWrapperRef.current;
    if (!element) return;
    const measure = () => {
      const { clientWidth, clientHeight } = element;
      if (clientWidth > 0 && clientHeight > 0) {
        setCanvasSize(size =>
          size?.width === clientWidth && size.height === clientHeight
            ? size
            : { width: clientWidth, height: clientHeight }
        );
      }
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  // biome-ignore lint/correctness/useExhaustiveDependencies: a new render key mounts a fresh instance with a fresh camera
  useEffect(() => {
    fitZoomRef.current = null;
    fitSettledRef.current = false;
    interactedRef.current = false;
    levelZoomRef.current = 1;
    followRef.current = null;
    setHoveredNode(null);
    fitLogRef.current = [];
    if (flightRef.current !== null) {
      window.clearTimeout(flightRef.current);
      flightRef.current = null;
    }
  }, [graphRenderKey]);

  // Forces are configured once per mounted instance. Every strength is a
  // per-node accessor, so a dataset change (a cluster opening or closing)
  // only needs the reheat the library already performs.
  // biome-ignore lint/correctness/useExhaustiveDependencies: graphReady re-runs this once the dynamically imported instance exists
  useEffect(() => {
    const graph = graphRef.current;
    if (!graph || !graphRenderKey) return;

    const isBubble = (node: d3Force.SimulationNodeDatum) => Boolean((node as GraphNode).aggregate);
    const members = (node: d3Force.SimulationNodeDatum) => (node as GraphNode).member_count || 1;

    // Bubbles repel hard and members softly; gravity toward the origin (or
    // toward the bubble a member came from) is what repulsion balances
    // against, so the map settles instead of spreading on every reheat.
    graph.d3Force('center', null);
    graph.d3Force(
      'charge',
      d3Force
        .forceManyBody()
        .strength(node => (isBubble(node) ? LAYOUT.BUBBLE_CHARGE : LAYOUT.MEMBER_CHARGE))
        .distanceMax(LAYOUT.CHARGE_REACH)
        .theta(1.1)
    );
    const gravityStrength = (node: d3Force.SimulationNodeDatum) => {
      const graphNode = node as GraphNode;
      if (graphNode.clusterAnchor) return LAYOUT.ANCHOR_GRAVITY;
      return graphNode.aggregate ? LAYOUT.BUBBLE_GRAVITY : LAYOUT.LOOSE_GRAVITY;
    };
    graph.d3Force(
      'gravityX',
      d3Force
        .forceX((node: d3Force.SimulationNodeDatum) => (node as GraphNode).clusterAnchor?.x ?? 0)
        .strength(gravityStrength)
    );
    graph.d3Force(
      'gravityY',
      d3Force
        .forceY((node: d3Force.SimulationNodeDatum) => (node as GraphNode).clusterAnchor?.y ?? 0)
        .strength(gravityStrength)
    );
    // Collision radius matches the painted radius, so spacing on the map is
    // spacing on screen.
    graph.d3Force(
      'collision',
      d3Force
        .forceCollide()
        .radius(node =>
          isBubble(node)
            ? clusterRadius(members(node)) + LAYOUT.BUBBLE_PADDING
            : LAYOUT.MEMBER_COLLISION
        )
        .strength(0.9)
    );

    // Links between bubbles stay long and weak so a heavily bridged set of
    // domains does not yank into a clump; member links use d3's degree-scaled
    // default so hubs do not collapse their neighbourhoods.
    const linkForce = graph.d3Force('link');
    if (linkForce && typeof linkForce.distance === 'function') {
      linkForce.distance((link: GraphLink) => {
        const ends = [link.source, link.target].filter(
          (end): end is GraphNode => typeof end === 'object' && end !== null
        );
        const bubbles = ends.filter(end => end.aggregate).length;
        if (bubbles === 2) return LAYOUT.BUBBLE_LINK;
        if (bubbles === 1) return LAYOUT.BRIDGE_LINK;
        return LAYOUT.MEMBER_LINK;
      });
    }
    if (linkForce && typeof linkForce.strength === 'function') {
      linkForce.strength((link: GraphLink) => {
        const ends = [link.source, link.target].filter(
          (end): end is GraphNode => typeof end === 'object' && end !== null
        );
        if (ends.length === 2 && ends.every(end => end.aggregate)) {
          return LAYOUT.BUBBLE_LINK_STRENGTH;
        }
        const degrees = ends.map(end => Math.max(end.degree || 1, 1));
        return 1 / Math.max(Math.min(...degrees), 1);
      });
    }

    const reheat = graph as ForceGraphMethods & { d3ReheatSimulation?: () => void };
    if (typeof reheat.d3ReheatSimulation === 'function') reheat.d3ReheatSimulation();
  }, [graphRenderKey, graphReady]);

  // The memory or area the camera went to, held in the middle until the layout
  // around it comes to rest or the reader moves the map.
  const followRef = useRef<{ id: string; isArea: boolean } | null>(null);
  const markInteracted = useCallback(() => {
    interactedRef.current = true;
    followRef.current = null;
  }, []);

  // The camera that frames the domain map, capped so the largest bubble
  // stays under its opening radius: a fit that opened a domain by itself
  // would make the map impossible to return to. An open cluster contributes
  // the spot its bubble occupied (its members' anchor) rather than the
  // spread of its members, so the fit means the same thing whether or not
  // anything is open and never has to wait for a collapse to land.
  const computeFit = useCallback((): CameraTarget | null => {
    const element = canvasWrapperRef.current;
    if (!element) return null;
    const width = element.clientWidth;
    const height = element.clientHeight;
    if (width === 0 || height === 0) return null;

    let minX = Number.POSITIVE_INFINITY;
    let minY = Number.POSITIVE_INFINITY;
    let maxX = Number.NEGATIVE_INFINITY;
    let maxY = Number.NEGATIVE_INFINITY;
    for (const node of graphDataRef.current.nodes) {
      let x = node.x;
      let y = node.y;
      let radius = 8;
      if (node.aggregate) {
        radius = clusterRadius(node.member_count || 1);
      } else if (node.clusterAnchor) {
        x = node.clusterAnchor.x;
        y = node.clusterAnchor.y;
        radius = node.clusterAnchor.radius;
      }
      if (x === undefined || y === undefined) continue;
      minX = Math.min(minX, x - radius);
      minY = Math.min(minY, y - radius);
      maxX = Math.max(maxX, x + radius);
      maxY = Math.max(maxY, y + radius);
    }
    if (!Number.isFinite(minX) || !Number.isFinite(minY)) return null;

    // Names need room at the sides, and below, where the controls sit too.
    const side = Math.min(GRAPH_DEFAULTS.FIT_PADDING, width * 0.12);
    const spanX = Math.max(maxX - minX, 1);
    const spanY = Math.max(maxY - minY, 1);
    const fit = Math.min(
      (width - side * 2) / spanX,
      (height - FIT_ROOM.top - FIT_ROOM.bottom) / spanY
    );
    const k = Math.min(Math.max(fit, MIN_ZOOM), zoomBoundsRef.current.domainCap, MAX_ZOOM);
    return {
      k,
      x: (minX + maxX) / 2,
      y: (minY + maxY) / 2 + (FIT_ROOM.bottom - FIT_ROOM.top) / 2 / k,
    };
  }, []);

  // Pan, then zoom. The library runs centerAt and zoom as two transitions on
  // the same element, and starting both at once lets the second interrupt
  // the first, which lands the camera short of the centre every time.
  const flightRef = useRef<number | null>(null);
  const flyTo = useCallback((target: CameraTarget, durationMs: number, why: string) => {
    const graph = graphRef.current;
    if (!graph) return;
    fitLogRef.current = [
      ...fitLogRef.current.slice(-7),
      { t: Math.round(performance.now()), k: Number(target.k.toFixed(3)), why },
    ];
    const element = canvasWrapperRef.current;
    if (element) element.dataset.fitLog = JSON.stringify(fitLogRef.current);
    if (flightRef.current !== null) window.clearTimeout(flightRef.current);
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      graph.centerAt(target.x, target.y);
      graph.zoom(target.k);
      return;
    }
    const half = Math.round(durationMs / 2);
    graph.centerAt(target.x, target.y, half);
    flightRef.current = window.setTimeout(() => {
      flightRef.current = null;
      graphRef.current?.zoom(target.k, half);
    }, half);
  }, []);

  // Once the domain map has settled, its bubbles stay where they are. Members
  // bloom around fixed anchors, the rest of the map holds still while one
  // domain is open, and the reader comes back to the same picture they left.
  // A bubble the reader drags keeps its new place for the same reason.
  const freezeBubbles = useCallback(() => {
    for (const node of graphDataRef.current.nodes) {
      if (!node.aggregate || node.fx !== undefined) continue;
      if (node.x === undefined || node.y === undefined) continue;
      node.fx = node.x;
      node.fy = node.y;
    }
  }, []);

  const effectiveZoom = useCallback((rawZoom: number) => {
    const fitZoom = fitZoomRef.current;
    return fitZoom ? rawZoom / fitZoom : 1;
  }, []);

  // The canvas is the only place that knows the camera, so it reports each
  // change up to the state that decides which clusters are open. Nothing here
  // is throttled: the expansion set only changes when a threshold is actually
  // crossed, and an unchanged set returns the previous reference.
  const reportViewport = useCallback(
    (transform: { k: number }) => {
      const graph = graphRef.current;
      const element = canvasWrapperRef.current;
      levelZoomRef.current = effectiveZoom(transform.k);
      // Surfaced on the wrapper so tests and browser automation can read the
      // camera without reaching into the canvas.
      if (element) {
        element.dataset.zoom = transform.k.toFixed(3);
        element.dataset.levelZoom = levelZoomRef.current.toFixed(3);
        element.dataset.fitSettled = String(fitSettledRef.current);
      }
      if (!graph || !fitSettledRef.current) return;

      const width = element?.clientWidth ?? 0;
      const height = element?.clientHeight ?? 0;
      if (width === 0 || height === 0) {
        onViewportChange(transform.k, null);
        return;
      }
      const topLeft = graph.screen2GraphCoords(0, 0);
      const bottomRight = graph.screen2GraphCoords(width, height);
      onViewportChange(transform.k, {
        minX: Math.min(topLeft.x, bottomRight.x),
        minY: Math.min(topLeft.y, bottomRight.y),
        maxX: Math.max(topLeft.x, bottomRight.x),
        maxY: Math.max(topLeft.y, bottomRight.y),
      });
    },
    [onViewportChange, effectiveZoom]
  );

  // The library also moves the camera while React renders it, when the canvas
  // changes size, and state cannot change in the middle of that.
  const handleZoom = useCallback(
    (transform: { k: number }) => queueMicrotask(() => reportViewport(transform)),
    [reportViewport]
  );

  // Frame the domain map once the layout has a shape. The fit is recorded
  // even when it is not applied, so a reader who started zooming before the
  // layout settled still gets label thresholds measured against the map.
  const settleFit = useCallback(
    (durationMs: number, why: string) => {
      const graph = graphRef.current;
      if (!graph) return;
      const target = computeFit();
      if (!target) return;
      fitZoomRef.current = target.k;
      const first = !fitSettledRef.current;
      fitSettledRef.current = true;
      if (!interactedRef.current) {
        flyTo(target, durationMs, why);
      } else if (first) {
        reportViewport({ k: graph.zoom() });
      }
    },
    [computeFit, flyTo, reportViewport]
  );

  // A memory is read above whatever covers the bottom of the map, at a zoom
  // where its name and neighbors fit.
  const flyToNode = useCallback(
    (id: string, durationMs: number) => {
      const graph = graphRef.current;
      const node = graphDataRef.current.nodes.find(item => item.id === id);
      if (!graph || node?.x === undefined || node.y === undefined) return;
      const open = node.clusterAnchor
        ? openingZoom(node.clusterAnchor.radius)
        : (fitZoomRef.current ?? 1) * 2;
      const k = Math.min(Math.max(graph.zoom(), open), MAX_ZOOM);
      flyTo({ k, x: node.x, y: node.y + coveredBottom / 2 / k }, durationMs, 'memory');
    },
    [flyTo, coveredBottom]
  );

  // Goes just past the zoom where an area crosses its own opening radius, so
  // the pin and the zoom agree about what the reader sees. A closed area is
  // its bubble; an open one is wherever its members have spread to.
  const flyToArea = useCallback(
    (areaId: string, durationMs: number) => {
      const graph = graphRef.current;
      if (!graph) return;
      const nodes = graphDataRef.current.nodes;
      const bubble = nodes.find(node => node.aggregate && (node.cluster_id || node.id) === areaId);
      const drawn = bubble ? [bubble] : nodes.filter(node => node.areaId === areaId);
      const radius = bubble
        ? clusterRadius(bubble.member_count || 1)
        : drawn[0]?.clusterAnchor?.radius;
      if (radius === undefined) return;
      const xs = drawn.map(node => node.x ?? 0);
      const ys = drawn.map(node => node.y ?? 0);
      const target = {
        k: Math.min(Math.max(graph.zoom(), openingZoom(radius)), MAX_ZOOM),
        x: (Math.min(...xs) + Math.max(...xs)) / 2,
        y: (Math.min(...ys) + Math.max(...ys)) / 2,
      };
      flyTo(target, durationMs, 'area');
    },
    [flyTo]
  );

  // Its neighbors open on the way in and push it aside, so the camera looks
  // again once the map has settled.
  const followArea = useCallback(
    (areaId: string) => {
      interactedRef.current = true;
      followRef.current = { id: areaId, isArea: true };
      flyToArea(areaId, 800);
    },
    [flyToArea]
  );

  // The layout keeps spreading for a few seconds after the first frame, so
  // the fit runs early (a short delay, so the reader is not staring at an
  // off-centre map) and again once the simulation actually stops. Neither
  // moves a camera the reader has already taken hold of, and node count is
  // deliberately not a trigger: a cluster opening changes it too, and
  // refitting there would zoom the camera back out and shut the cluster the
  // reader just opened.
  const handleEngineStop = useCallback(() => {
    freezeBubbles();
    const follow = followRef.current;
    if (follow) (follow.isArea ? flyToArea : flyToNode)(follow.id, 400);
    if (fitSettledRef.current && interactedRef.current) return;
    settleFit(400, 'engine-stop');
  }, [freezeBubbles, settleFit, flyToNode, flyToArea]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: graphRenderKey is the intentional re-fit trigger
  useEffect(() => {
    if (!graphReady) return;
    const timer = setTimeout(() => settleFit(600, 'backstop'), 1500);
    return () => clearTimeout(timer);
  }, [graphRenderKey, graphReady, settleFit]);

  // An area may have to open before the memory exists on the map, so this looks
  // again whenever the map changes until the request is met.
  const focusedTokenRef = useRef(0);
  const focusTimerRef = useRef<number | undefined>(undefined);
  useEffect(() => {
    if (!focus || focus.token === focusedTokenRef.current) return;
    if (!graphData.nodes.some(node => node.id === focus.id)) return;
    focusedTokenRef.current = focus.token;
    interactedRef.current = true;
    followRef.current = { id: focus.id, isArea: false };
    // The library lays new members out on its next tick; before that they are
    // still stacked where their area was.
    focusTimerRef.current = window.setTimeout(() => flyToNode(focus.id, 700), 80);
  }, [focus, graphData, flyToNode]);
  useEffect(() => () => window.clearTimeout(focusTimerRef.current), []);

  const palette = GRAPH_PALETTES[theme];
  const marks = useMemo<GraphMarks>(
    () => ({
      selectedId: selectedNodeId,
      hostId: selectedHostId,
      hoveredId: hoveredNode,
      searching,
      types,
    }),
    [selectedNodeId, selectedHostId, hoveredNode, searching, types]
  );
  const openAreas = useMemo<OpenArea[]>(
    () =>
      [...openAreaLabels].map(([id, label]) => {
        const members = graphData.nodes.filter(node => !node.aggregate && node.areaId === id);
        const namesake = members.find(node => node.label === label);
        return { id, label, members, ...(namesake ? { namesake } : {}) };
      }),
    [openAreaLabels, graphData]
  );

  const [labels, setLabels] = useState<LabelPainter | null>(null);
  // Names are measured once, so they wait for the face they will be set in.
  useEffect(() => {
    let current = true;
    const family =
      getComputedStyle(document.documentElement).getPropertyValue('--font-saira').trim() ||
      'Saira, sans-serif';
    const ready = () => current && setLabels(new LabelPainter(family));
    if (document.fonts?.load) {
      Promise.all([
        document.fonts.load(`600 15px ${family}`),
        document.fonts.load(`800 19px ${family}`),
      ]).then(ready, ready);
    } else {
      ready();
    }
    return () => {
      current = false;
    };
  }, []);

  // One view object, refreshed per frame, shared by everything that paints.
  const viewRef = useRef<GraphView>({ scale: 1, minX: 0, minY: 0, maxX: 0, maxY: 0 });

  const paintUnder = useCallback(
    (ctx: CanvasRenderingContext2D, scale: number) => {
      const view = viewRef.current;
      const { a, e, f } = ctx.getTransform();
      view.scale = scale;
      view.minX = -e / a;
      view.minY = -f / a;
      view.maxX = (ctx.canvas.width - e) / a;
      view.maxY = (ctx.canvas.height - f) / a;
      paintOpenAreas(ctx, openAreas, view, palette);
      paintLinks(ctx, graphData.links, view, marks, palette);
    },
    [graphData, openAreas, marks, palette]
  );

  const paintOver = useCallback(
    (ctx: CanvasRenderingContext2D) => {
      const view = viewRef.current;
      paintNodes(ctx, graphData.nodes, view, marks, palette);
      labels?.paint(ctx, graphData.nodes, openAreas, view, levelZoomRef.current, marks, palette);
    },
    [graphData, openAreas, marks, palette, labels]
  );

  // The library repaints when this callback changes, and only then: its frame
  // hooks do not count as a change. It draws nothing itself.
  // biome-ignore lint/correctness/useExhaustiveDependencies: every paint input is a reason to repaint
  const paintNothing = useMemo(() => () => undefined, [paintUnder, paintOver]);

  const handleCanvasNodeClick = useCallback(
    (node: GraphNode) => {
      onNodeClick(node);
      const graph = graphRef.current;
      if (!graph || node.x === undefined || node.y === undefined) return;
      interactedRef.current = true;

      if (node.aggregate) {
        followArea(node.cluster_id || node.id);
        return;
      }

      if (selectedNodeId === node.id) return;
      flyToNode(node.id, 700);
    },
    [onNodeClick, selectedNodeId, followArea, flyToNode]
  );

  const zoomIn = useCallback(() => {
    const graph = graphRef.current;
    if (!graph) return;
    markInteracted();
    graph.zoom(Math.min(graph.zoom() * 1.5, MAX_ZOOM), 300);
  }, [markInteracted]);

  const zoomOut = useCallback(() => {
    const graph = graphRef.current;
    if (!graph) return;
    markInteracted();
    graph.zoom(Math.max(graph.zoom() / 1.5, MIN_ZOOM), 300);
  }, [markInteracted]);

  const zoomToLevel = useCallback(
    (level: 'domains' | 'entities') => {
      const graph = graphRef.current;
      if (!graph) return;
      markInteracted();
      if (level === 'domains') {
        // The fit frames the map by bubble positions and anchors, so it is
        // the same camera whether the clusters have folded yet or not.
        const target = computeFit();
        if (!target) return;
        fitZoomRef.current = target.k;
        flyTo(target, 600, 'domains');
        return;
      }
      const entityZoom = zoomBoundsRef.current.entity;
      if (entityZoom) graph.zoom(Math.min(entityZoom, MAX_ZOOM), 600);
    },
    [computeFit, flyTo, markInteracted]
  );

  useImperativeHandle(ref, () => ({ zoomIn, zoomOut, zoomToLevel, flyToArea: followArea }), [
    zoomIn,
    zoomOut,
    zoomToLevel,
    followArea,
  ]);

  return (
    <div
      ref={canvasWrapperRef}
      className="absolute inset-0"
      onWheelCapture={markInteracted}
      onPointerDownCapture={markInteracted}
    >
      <ForceGraph2D
        key={graphRenderKey}
        ref={attachGraph as unknown as MutableRefObject<ForceGraphMethods | undefined>}
        graphData={graphData as { nodes: object[]; links: object[] }}
        width={canvasSize?.width}
        height={canvasSize?.height}
        nodeLabel={() => ''}
        nodeCanvasObject={paintNothing}
        nodeCanvasObjectMode={() => 'replace'}
        nodePointerAreaPaint={
          paintHitArea as (
            node: object,
            color: string,
            ctx: CanvasRenderingContext2D,
            globalScale: number
          ) => void
        }
        linkVisibility={false}
        onRenderFramePre={paintUnder}
        onRenderFramePost={paintOver}
        onNodeClick={handleCanvasNodeClick as (node: object, event: MouseEvent) => void}
        onNodeHover={node => setHoveredNode((node as GraphNode)?.id || null)}
        onEngineStop={handleEngineStop}
        cooldownTicks={GRAPH_DEFAULTS.COOLDOWN_TICKS}
        warmupTicks={GRAPH_DEFAULTS.WARMUP_TICKS}
        backgroundColor={palette.page}
        enableZoomInteraction={true}
        enablePanInteraction={true}
        enableNodeDrag={true}
        minZoom={MIN_ZOOM}
        maxZoom={MAX_ZOOM}
        d3AlphaDecay={GRAPH_DEFAULTS.ALPHA_DECAY}
        d3VelocityDecay={GRAPH_DEFAULTS.VELOCITY_DECAY}
        onZoom={handleZoom}
        onZoomEnd={handleZoom}
      />
    </div>
  );
});
