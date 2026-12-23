import { getEntityHex } from '@/lib/constants/entities';
import type { Theme } from '@/lib/theme';
import type { GraphLink, GraphNode } from './graph-types';
import type { Honeycomb } from './honeycomb';
import { clusterRadius } from './semantic-zoom';

/** Theme colors as hex: a canvas cannot read CSS variables. */
export interface GraphPalette {
  page: string;
  /** The line between neighboring cells, and around a node. */
  seam: string;
  /** The ground under an open area. */
  ground: string;
  line: string;
  lineActive: string;
  /** A node the search leaves out. */
  quiet: string;
  text: string;
  textMuted: string;
}

export const GRAPH_PALETTES: Record<Theme, GraphPalette> = {
  neon: {
    page: '#07050d',
    seam: '#07050d',
    ground: '#130c26',
    line: '#4a4168',
    lineActive: '#f4f0ff',
    quiet: '#2a1d4d',
    text: '#f4f0ff',
    textMuted: '#b3a8cf',
  },
  dawn: {
    page: '#f3eeff',
    seam: '#120a24',
    ground: '#ffffff',
    line: '#a897d6',
    lineActive: '#120a24',
    quiet: '#cbbcf0',
    text: '#120a24',
    textMuted: '#574a78',
  },
};

const MAGENTA = '#e135ff';
const INK = '#07050d';

const HALF_WIDTH = Math.sqrt(3) / 2;
/** Smallest an area paints on screen, so its cells stay visible far out. */
const MIN_AREA_SCREEN_RADIUS = 14;
/** Largest a node paints on screen, so a close zoom shows names, not slabs. */
const MAX_NODE_SCREEN_RADIUS = 26;
const MAX_PROJECT_SCREEN_RADIUS = 38;
const MIN_SELECTED_SCREEN_RADIUS = 16;
/** Below this many pixels six corners look like a square anyway. */
const SPECK = 2;

/** The part of the graph on screen, in graph units, and its zoom. */
export interface GraphView {
  scale: number;
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
}

export interface GraphMarks {
  selectedId: string | null;
  /** The closed area the selected memory is inside of. */
  hostId: string | null;
  hoveredId: string | null;
  /** Whether anything but the matches should go quiet. */
  searching: boolean;
  /** Kinds asked for, or none for all of them. */
  types: readonly string[];
}

export interface OpenArea {
  id: string;
  label: string;
  members: GraphNode[];
  /** The member the area is named after, whose own name says it already. */
  namesake?: GraphNode;
}

/** Corner radius a node paints at, in graph units. */
export function paintedRadius(node: GraphNode, scale: number): number {
  if (node.aggregate) {
    return Math.max(clusterRadius(node.member_count || 1), MIN_AREA_SCREEN_RADIUS / scale);
  }
  const cap = node.isProject ? MAX_PROJECT_SCREEN_RADIUS : MAX_NODE_SCREEN_RADIUS;
  return Math.min(node.radius ?? 6, cap / scale);
}

/** Largest a cell gets, in graph units, so a small area is a few cells, not big ones. */
const MAX_CELL = 5.4;

function cellRadius(node: GraphNode, honeycomb: Honeycomb, scale: number): number {
  return Math.min(paintedRadius(node, scale) / honeycomb.extent, MAX_CELL);
}

type PathTarget = Pick<CanvasRenderingContext2D, 'moveTo' | 'lineTo' | 'closePath'>;

function traceHex(path: PathTarget, x: number, y: number, radius: number) {
  const half = radius * HALF_WIDTH;
  const quarter = radius / 2;
  path.moveTo(x, y - radius);
  path.lineTo(x + half, y - quarter);
  path.lineTo(x + half, y + quarter);
  path.lineTo(x, y + radius);
  path.lineTo(x - half, y + quarter);
  path.lineTo(x - half, y - quarter);
  path.closePath();
}

function fillHex(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  radius: number,
  color: string
) {
  ctx.fillStyle = color;
  ctx.beginPath();
  traceHex(ctx, x, y, radius);
  ctx.fill();
}

/** Solid color around a shape with a sliver of page between the two. */
const OUTLINE = { selected: { gap: 3, width: 5 }, hovered: { gap: 3, width: 2 } } as const;

interface HoneycombPaths {
  all: Path2D;
  byType: Map<string, Path2D>;
}

// The cells of an area only change when its contents do, so they are traced
// once and scaled into place on every frame.
const honeycombPaths = new WeakMap<Honeycomb, HoneycombPaths>();
const CELL_RADIUS = 0.93;

function pathsFor(honeycomb: Honeycomb): HoneycombPaths {
  const known = honeycombPaths.get(honeycomb);
  if (known) return known;
  const all = new Path2D();
  const byType = new Map<string, Path2D>();
  for (const cell of honeycomb.cells) {
    const path = byType.get(cell.type) ?? new Path2D();
    byType.set(cell.type, path);
    traceHex(path, cell.x, cell.y, CELL_RADIUS);
    traceHex(all, cell.x, cell.y, CELL_RADIUS);
  }
  const paths = { all, byType };
  honeycombPaths.set(honeycomb, paths);
  return paths;
}

function paintHoneycomb(
  ctx: CanvasRenderingContext2D,
  node: GraphNode,
  honeycomb: Honeycomb,
  scale: number,
  palette: GraphPalette,
  outline: { gap: number; width: number; color: string } | null,
  quiet: boolean,
  types: readonly string[]
) {
  const { all, byType } = pathsFor(honeycomb);
  const cell = cellRadius(node, honeycomb, scale);
  ctx.save();
  ctx.translate(node.x ?? 0, node.y ?? 0);
  ctx.scale(cell, cell);
  const pixel = 1 / (scale * cell);
  ctx.lineJoin = 'miter';
  if (outline) {
    ctx.strokeStyle = outline.color;
    ctx.lineWidth = (outline.gap + outline.width) * 2 * pixel;
    ctx.stroke(all);
  }
  // Lines end at the area's edge instead of showing through its seams.
  ctx.strokeStyle = outline ? palette.page : palette.seam;
  ctx.lineWidth = Math.max((outline?.gap ?? 2) * 2 * pixel, 0.3);
  ctx.stroke(all);
  if (quiet || types.length > 0) {
    ctx.fillStyle = palette.quiet;
    ctx.fill(all);
  }
  if (!quiet) {
    for (const [type, cells] of byType) {
      if (types.length > 0 && !types.includes(type)) continue;
      ctx.fillStyle = getEntityHex(type);
      ctx.fill(cells);
    }
  }
  ctx.restore();
}

function outlineFor(node: GraphNode, marks: GraphMarks, palette: GraphPalette) {
  if (node.id === marks.selectedId || node.id === marks.hostId) {
    return { ...OUTLINE.selected, color: MAGENTA };
  }
  if (node.id === marks.hoveredId) return { ...OUTLINE.hovered, color: palette.text };
  return null;
}

function isInView(view: GraphView, x: number, y: number, margin: number): boolean {
  return (
    x + margin >= view.minX &&
    x - margin <= view.maxX &&
    y + margin >= view.minY &&
    y - margin <= view.maxY
  );
}

function isActive(source: GraphNode, target: GraphNode, marks: GraphMarks): boolean {
  return (
    source.id === marks.selectedId ||
    target.id === marks.selectedId ||
    source.id === marks.hoveredId ||
    target.id === marks.hoveredId
  );
}

/** Every line in one of two strokes: the quiet ones, then those of the node in hand. */
export function paintLinks(
  ctx: CanvasRenderingContext2D,
  links: GraphLink[],
  view: GraphView,
  marks: GraphMarks,
  palette: GraphPalette
) {
  const inHand = marks.selectedId !== null || marks.hoveredId !== null;
  for (const active of inHand ? [false, true] : [false]) {
    ctx.beginPath();
    for (const { source, target } of links) {
      if (typeof source !== 'object' || typeof target !== 'object') continue;
      if (inHand && isActive(source, target, marks) !== active) continue;
      ctx.moveTo(source.x ?? 0, source.y ?? 0);
      ctx.lineTo(target.x ?? 0, target.y ?? 0);
    }
    ctx.strokeStyle = active ? palette.lineActive : palette.line;
    ctx.lineWidth = (active ? 3 : 2) / view.scale;
    ctx.stroke();
  }
}

export function paintNodes(
  ctx: CanvasRenderingContext2D,
  nodes: GraphNode[],
  view: GraphView,
  marks: GraphMarks,
  palette: GraphPalette
) {
  const { scale } = view;
  for (const node of nodes) {
    const x = node.x ?? 0;
    const y = node.y ?? 0;
    let radius = paintedRadius(node, scale);
    if (!isInView(view, x, y, radius + 12 / scale)) continue;
    const quiet = marks.searching && !node.isSearchMatch;
    const outline = outlineFor(node, marks, palette);

    if (node.honeycomb) {
      paintHoneycomb(ctx, node, node.honeycomb, scale, palette, outline, quiet, marks.types);
      continue;
    }

    const color = quiet && !outline ? palette.quiet : (node.fill ?? palette.quiet);
    if (outline) {
      radius = Math.max(radius, MIN_SELECTED_SCREEN_RADIUS / scale);
      fillHex(ctx, x, y, radius + (outline.gap + outline.width) / scale, outline.color);
      fillHex(ctx, x, y, radius + outline.gap / scale, palette.page);
    } else if (radius * scale < SPECK) {
      ctx.fillStyle = color;
      ctx.fillRect(x - radius, y - radius, radius * 2, radius * 2);
      continue;
    } else {
      fillHex(ctx, x, y, radius + 1.5 / scale, palette.seam);
    }
    fillHex(ctx, x, y, radius, color);
  }
}

/** Finds the middle and reach of an open area without building anything. */
const reach = { x: 0, y: 0, radius: 0 };

function measureArea(area: OpenArea, scale: number): boolean {
  if (area.members.length < 2) return false;
  let minX = Number.POSITIVE_INFINITY;
  let minY = Number.POSITIVE_INFINITY;
  let maxX = Number.NEGATIVE_INFINITY;
  let maxY = Number.NEGATIVE_INFINITY;
  for (const node of area.members) {
    if (node.x === undefined || node.y === undefined) return false;
    minX = Math.min(minX, node.x);
    minY = Math.min(minY, node.y);
    maxX = Math.max(maxX, node.x);
    maxY = Math.max(maxY, node.y);
  }
  reach.x = (minX + maxX) / 2;
  reach.y = (minY + maxY) / 2;
  let far = 0;
  for (const node of area.members) {
    const dx = Math.abs((node.x ?? 0) - reach.x);
    const dy = Math.abs((node.y ?? 0) - reach.y);
    // How far out this point is, measured in hexagons rather than circles.
    far = Math.max(far, dx / HALF_WIDTH, dy + dx * Math.tan(Math.PI / 6));
  }
  reach.radius = far + 44 / scale;
  return true;
}

/** The ground each open area stands on: one flat hexagon under its members. */
export function paintOpenAreas(
  ctx: CanvasRenderingContext2D,
  areas: OpenArea[],
  view: GraphView,
  palette: GraphPalette
) {
  for (const area of areas) {
    if (!measureArea(area, view.scale)) continue;
    fillHex(ctx, reach.x, reach.y, reach.radius + 4 / view.scale, palette.page);
    fillHex(ctx, reach.x, reach.y, reach.radius, palette.ground);
  }
}

const LABEL_CHARS = 30;
const MAX_LABELS = 140;
/** Nodes a name keeps clear of. Past this many the map is too dense to try. */
const MAX_OBSTACLES = 260;
/** How much of a node a name has to leave uncovered. */
const KEEP_CLEAR = 0.7;
/** From this many fitted-map zooms in, names beyond the landmarks appear. */
const NAMES_FROM = 1.5;
/** A map this small has room for every name at once. */
const FEW = 40;

interface LabelStyle {
  size: number;
  weight: number;
}

const STYLES = {
  area: { size: 19, weight: 800 },
  project: { size: 17, weight: 800 },
  memory: { size: 15, weight: 600 },
} as const satisfies Record<string, LabelStyle>;

/** Draws names under nodes, most important first, and skips any that would collide. */
export class LabelPainter {
  private readonly fonts: Record<keyof typeof STYLES, string>;
  private readonly measured: Record<
    keyof typeof STYLES,
    Map<string, { text: string; width: number }>
  > = { area: new Map(), project: new Map(), memory: new Map() };
  private readonly placed = new Float32Array((MAX_LABELS + MAX_OBSTACLES) * 4);
  private count = 0;
  private limit = 0;

  constructor(family: string) {
    const font = ({ size, weight }: LabelStyle) => `${weight} ${size}px ${family}`;
    this.fonts = {
      area: font(STYLES.area),
      project: font(STYLES.project),
      memory: font(STYLES.memory),
    };
  }

  paint(
    ctx: CanvasRenderingContext2D,
    nodes: GraphNode[],
    areas: OpenArea[],
    view: GraphView,
    levelZoom: number,
    marks: GraphMarks,
    palette: GraphPalette
  ) {
    this.count = 0;
    ctx.save();
    // Names are set in screen pixels, so they stay one size and one glyph run
    // at every zoom.
    ctx.scale(1 / view.scale, 1 / view.scale);
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    ctx.lineJoin = 'round';
    ctx.lineWidth = 5;
    if ('fontStretch' in ctx) ctx.fontStretch = 'semi-expanded';

    for (const node of nodes) {
      if (node.id === marks.selectedId) this.label(ctx, node, view, palette, 'selected');
      else if (node.id === marks.hoveredId) this.label(ctx, node, view, palette, 'hovered');
    }
    for (const area of areas) {
      if (measureArea(area, view.scale)) this.areaName(ctx, area, view, palette);
    }
    this.avoid(nodes, view);
    const everyName = levelZoom >= NAMES_FROM || nodes.length <= FEW;
    // The list ends with the node painted on top, which is the one that matters most.
    for (let index = nodes.length - 1; index >= 0 && this.count < this.limit; index--) {
      const node = nodes[index];
      if (node.id === marks.selectedId || node.id === marks.hoveredId) continue;
      if (marks.searching && !node.isSearchMatch) continue;
      if (!everyName && !node.aggregate && !node.isProject && !marks.searching) continue;
      this.label(ctx, node, view, palette, 'plain');
    }
    ctx.restore();
  }

  /** Takes the middle of every node big enough to read as one. */
  private avoid(nodes: GraphNode[], view: GraphView) {
    const { scale } = view;
    const first = this.count;
    for (const node of nodes) {
      if (node.aggregate) continue;
      const x = node.x ?? 0;
      const y = node.y ?? 0;
      const radius = paintedRadius(node, scale);
      if (radius * scale < 8 || !isInView(view, x, y, radius)) continue;
      if (this.count - first >= MAX_OBSTACLES) {
        this.count = first;
        break;
      }
      const half = radius * scale * KEEP_CLEAR;
      this.claim(x * scale - half, y * scale - half, half * 2, half * 2, true);
    }
    this.limit = Math.min(this.count + MAX_LABELS, this.placed.length / 4);
  }

  private label(
    ctx: CanvasRenderingContext2D,
    node: GraphNode,
    view: GraphView,
    palette: GraphPalette,
    state: 'plain' | 'hovered' | 'selected'
  ) {
    const x = node.x ?? 0;
    const y = node.y ?? 0;
    const radius = paintedRadius(node, view.scale);
    if (!isInView(view, x, y, radius + 60 / view.scale)) return;

    const kind = node.aggregate ? 'area' : node.isProject ? 'project' : 'memory';
    const { size } = STYLES[kind];
    ctx.font = this.fonts[kind];
    const { text, width } = this.measure(ctx, node, kind);
    const outlined = state === 'plain' ? 0 : 10;
    const left = x * view.scale - width / 2;
    const below = node.honeycomb
      ? node.honeycomb.bottom * cellRadius(node, node.honeycomb, view.scale)
      : radius;
    const top = (y + below) * view.scale + 9 + outlined;
    if (!this.claim(left - 6, top - 2, width + 12, size + 6, state !== 'plain')) return;

    if (state === 'plain') {
      ctx.strokeStyle = node.areaId ? palette.ground : palette.page;
      ctx.strokeText(text, x * view.scale, top);
      ctx.fillStyle = palette.text;
      ctx.fillText(text, x * view.scale, top);
      return;
    }
    ctx.fillStyle = state === 'selected' ? MAGENTA : palette.text;
    ctx.fillRect(left - 10, top - 5, width + 20, size + 10);
    ctx.fillStyle = state === 'selected' ? INK : palette.page;
    ctx.fillText(text, x * view.scale, top);
  }

  /** The name rides the top of its ground, and stays in sight while the reader is inside it. */
  private areaName(
    ctx: CanvasRenderingContext2D,
    area: OpenArea,
    view: GraphView,
    palette: GraphPalette
  ) {
    const middleX = (view.minX + view.maxX) / 2;
    const middleY = (view.minY + view.maxY) / 2;
    const inside =
      Math.hypot(reach.x - middleX, reach.y - middleY) < reach.radius ||
      isInView(view, reach.x, reach.y - reach.radius, 0);
    if (!inside) return;
    const { namesake } = area;
    if (namesake && isInView(view, namesake.x ?? 0, namesake.y ?? 0, 0)) return;
    ctx.font = this.fonts.area;
    const { text, width } = this.measure(ctx, area, 'area');
    const inset = width / 2 + 16;
    const x = Math.min(
      Math.max(reach.x * view.scale, view.minX * view.scale + inset),
      view.maxX * view.scale - inset
    );
    const top = Math.max(
      (reach.y - reach.radius) * view.scale - STYLES.area.size - 8,
      view.minY * view.scale + 14
    );
    if (!this.claim(x - width / 2 - 6, top - 2, width + 12, STYLES.area.size + 6, false)) return;
    ctx.strokeStyle = palette.page;
    ctx.strokeText(text, x, top);
    ctx.fillStyle = palette.textMuted;
    ctx.fillText(text, x, top);
  }

  private measure(
    ctx: CanvasRenderingContext2D,
    named: { label: string; name?: string; id: string },
    kind: keyof typeof STYLES
  ) {
    const full = named.label || named.name || named.id;
    const known = this.measured[kind].get(full);
    if (known) return known;
    const text = full.length > LABEL_CHARS ? `${full.slice(0, LABEL_CHARS - 1).trimEnd()}…` : full;
    const measured = { text, width: ctx.measureText(text).width };
    this.measured[kind].set(full, measured);
    return measured;
  }

  /** Takes a rectangle for a name unless another one has it. */
  private claim(x: number, y: number, width: number, height: number, always: boolean): boolean {
    const { placed } = this;
    if (this.count * 4 >= placed.length) return false;
    if (!always) {
      for (let index = 0; index < this.count * 4; index += 4) {
        if (
          x < placed[index] + placed[index + 2] &&
          x + width > placed[index] &&
          y < placed[index + 1] + placed[index + 3] &&
          y + height > placed[index + 1]
        ) {
          return false;
        }
      }
    }
    const at = this.count * 4;
    placed[at] = x;
    placed[at + 1] = y;
    placed[at + 2] = width;
    placed[at + 3] = height;
    this.count += 1;
    return true;
  }
}

/** Paints where a node takes the pointer: never smaller than a fingertip can hit. */
export function paintHitArea(
  node: GraphNode,
  color: string,
  ctx: CanvasRenderingContext2D,
  scale: number
) {
  const radius = Math.max(paintedRadius(node, scale), 11 / scale);
  fillHex(ctx, node.x ?? 0, node.y ?? 0, radius, color);
}
