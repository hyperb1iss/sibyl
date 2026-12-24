import { type Camera, flight, type Margin, viewOf } from './hive-camera';
import { cellColors, type KindPaint, type Light, withDelays } from './hive-colors';
import { type Grouping, type HiveData, type Neighbors, neighborsOf } from './hive-data';
import { listen } from './hive-input';
import { type Arrangement, arrange, type Territory } from './hive-layout';
import { HiveMarks, hasRunners, isLanding, type Landing, PICKABLE, type Tie } from './hive-marks';
import { type OverlayColors, type Point, projector } from './hive-overlay';
import { HiveRenderer, ICON_TILE, type Rgb } from './hive-renderer';
import { countUpTo, momentAt, type Timeline, timelineOf } from './hive-time';

export interface HivePaint {
  kind: (kind: string) => KindPaint;
  cells: { page: Rgb; plate: Rgb; quiet: Rgb; ink: Rgb; paper: Rgb };
  overlay: OverlayColors;
}

/** What the page around the map needs to know, whenever any of it changes. */
export interface HiveView {
  data: HiveData | null;
  hovered: { cell: number | null; territory: Territory | null; at: Point } | null;
  selected: { cell: number; related: number[] } | null;
  focused: { territory: Territory; ties: Territory[] } | null;
  /** The date a replay has reached and how much is on the map by then. */
  replay: { date: number; count: number } | null;
  /** Whether the camera shows all of it, and not somewhere the reader went. */
  isWhole: boolean;
}

export const NOTHING_IN_VIEW: HiveView = {
  data: null,
  hovered: null,
  selected: null,
  focused: null,
  replay: null,
  isWhole: true,
};

export interface HiveOptions {
  paint: HivePaint;
  family: string;
  kindRank: (kind: string) => number;
  /** For people who asked for less motion: every change is there at once. */
  still: boolean;
  /** What covers the edges of the map, with or without a memory open beside it. */
  margin: (open: boolean) => Margin;
  onView: (view: HiveView) => void;
  /** A memory was picked on the map, or let go. */
  onPick: (id: string | null) => void;
  /** The browser took the graphics context away. */
  onLost: () => void;
}

const NEAREST = 130;
const REPLAY_MS = 16_000;
/** More arrivals than this at once are shown as growth, not one by one. */
const MOST_LANDINGS = 12;

const clamp = (value: number, low = 0, high = 1) => Math.min(high, Math.max(low, value));
const easeInOut = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2);

type Change = 'intro' | 'morph' | 'shade' | 'lit' | 'marks' | 'links' | 'camera';

type Aim = 'whole' | 'focused' | 'selected';

interface Tween {
  start: number;
  length: number;
  done?: () => void;
}

/** How cells were before a change, by their place in the data after it. */
type Before = Pick<Arrangement, 'x' | 'y' | 'shown'> & { lit: Uint8Array };

/**
 * The map. It owns two canvases inside `stage`: cells on the GPU, and names,
 * links and what is picked over them. The page tells it what to show, and
 * hears back through `onView` and `onPick`.
 */
export class Hive {
  private readonly canvas = document.createElement('canvas');
  private readonly overlay = document.createElement('canvas');
  private readonly ctx: CanvasRenderingContext2D;
  private readonly renderer: HiveRenderer;
  private readonly marks: HiveMarks;
  private readonly cleanup: Array<() => void> = [];
  private readonly tweens = new Map<Change, Tween>();
  private paint: HivePaint;

  private data: HiveData | null = null;
  /** Data that came in during a replay, which is not to be interrupted. */
  private waiting: HiveData | null = null;
  private places: ReadonlyMap<string, number> = new Map();
  private now: Arrangement | null = null;
  private neighbors: Neighbors = { start: new Uint32Array(1), list: new Uint32Array() };
  private timeline: Timeline = { order: new Uint32Array(), births: new Float32Array() };
  private kinds: KindPaint[] = [];
  private colors: Uint8Array = new Uint8Array();
  /** Per cell: birth, lit before, lit after, and when the light reaches it. */
  private state = new Float32Array();
  private grouping: Grouping = 'project';
  private light: Light = 'newest';
  private hidden: ReadonlySet<string> = new Set();
  private ties = new Map<number, Tie[]>();
  private birthsAt = new Map<number, Float32Array>();

  private camera: Camera = { x: 0, y: 0, zoom: 1 };
  private width = 1;
  private height = 1;
  private ratio = 1;
  private frame = 0;
  /** Whether the cells themselves have to be drawn again, not only the marks. */
  private moved = true;
  /** What the camera was sent to, until the reader moves it by hand. */
  private aim: Aim | null = 'whole';
  private flightPath: ReturnType<typeof flight> | null = null;
  private drift: Point | null = null;

  private selected: HiveView['selected'] = null;
  private focused: number | null = null;
  private hovered: { cell: number | null; territory: number | null; at: Point } | null = null;
  private matches: number[] | null = null;
  private replaying: { start: number } | null = null;
  private landings: Landing[] = [];
  private view = NOTHING_IN_VIEW;

  constructor(
    private readonly stage: HTMLElement,
    private readonly options: HiveOptions
  ) {
    this.paint = options.paint;
    for (const layer of [this.canvas, this.overlay]) {
      layer.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;display:block';
    }
    this.overlay.style.touchAction = 'none';
    const ctx = this.overlay.getContext('2d');
    if (!ctx) throw new Error('This browser cannot draw the map');
    this.ctx = ctx;
    this.renderer = new HiveRenderer(this.canvas);
    this.marks = new HiveMarks(ctx, options.family);
    stage.append(this.canvas, this.overlay);

    const lost = (event: Event) => {
      event.preventDefault();
      options.onLost();
    };
    this.canvas.addEventListener('webglcontextlost', lost);
    this.cleanup.push(() => this.canvas.removeEventListener('webglcontextlost', lost));
    const resize = new ResizeObserver(() => this.resize());
    resize.observe(stage);
    this.cleanup.push(() => resize.disconnect());
    this.cleanup.push(
      listen(this.overlay, {
        hover: at => this.hover(at),
        leave: () => this.hover(null),
        press: at => this.press(at),
        grab: () => {
          this.halt();
          this.hover(null);
        },
        drag: by => this.drag(by),
        fling: speed => {
          this.overlay.style.cursor = '';
          if (!options.still) this.drift = speed;
          this.wake();
        },
        zoom: (factor, at) => {
          const wasOver = this.hovered !== null;
          this.zoomBy(factor, at, 0);
          if (wasOver) this.hover(at);
        },
      })
    );
    this.resize();
  }

  dispose() {
    cancelAnimationFrame(this.frame);
    for (const undo of this.cleanup) undo();
    this.renderer.dispose();
    this.canvas.remove();
    this.overlay.remove();
  }

  // ------------------------------------------------------------ what is shown

  /** The first map unfolds. Later ones grow out of it, and what is new lands. */
  setData(data: HiveData) {
    if (data === this.data) return;
    if (this.replaying) {
      this.waiting = data;
      return;
    }
    const known = { data: this.data, now: this.now, places: this.places, state: this.state };
    const focusedId = this.focused === null ? null : known.now?.territories[this.focused]?.id;
    const selectedId = this.selected && known.data?.ids[this.selected.cell];
    const matchedIds = this.matches?.map(index => known.data?.ids[index] ?? '');
    const pointer = this.hovered?.at ?? null;
    this.hovered = null;
    this.data = data;
    this.places = new Map(data.ids.map((id, index) => [id, index]));
    this.neighbors = neighborsOf(data);
    this.kinds = data.kinds.map(this.paint.kind);
    this.renderer.setIcons(iconSheet(this.kinds));
    const now = this.arrangement(data);
    this.now = now;
    const slot = now.territories.findIndex(({ id }) => id === focusedId);
    this.focused = slot < 0 ? null : slot;
    this.selected = this.selectionOf(selectedId || null);
    this.matches = matchedIds?.flatMap(id => this.places.get(id) ?? []) ?? null;
    if (!known.data || !known.now) {
      this.uploadAll(data, now);
      this.aim = 'whole';
      this.camera = this.aimed() ?? this.camera;
      this.tween('intro', 1500);
      this.report();
      return;
    }

    const from = data.ids.map(id => known.places.get(id) ?? -1);
    const { x, y, shown } = known.now;
    this.uploadAll(data, now, {
      x: Float32Array.from(from, index => x[index] ?? 0),
      y: Float32Array.from(from, index => y[index] ?? 0),
      shown: Uint8Array.from(from, index => shown[index] ?? 0),
      lit: Uint8Array.from(from, index => known.state[index * 4 + 2] ?? 1),
    });
    this.tween('morph', 700);
    const fresh = [...from.keys()].filter(index => from[index] < 0 && now.shown[index]);
    if (!this.options.still && fresh.length <= MOST_LANDINGS) {
      const start = performance.now() + 250;
      this.landings = fresh.map((index, order) => ({ index, start: start + order * 180 }));
    }
    this.follow();
    // While the camera moves, nothing stays under the pointer.
    this.hover(this.flightPath ? null : pointer);
  }

  /** Keeps what the camera was sent to in view while the map changes around it. */
  private follow() {
    if (this.aim === 'focused' && this.focused === null) this.aim = 'whole';
    const to = this.aimed();
    if (!to) return;
    const { camera } = this;
    const aside = Math.hypot(to.x - camera.x, to.y - camera.y) * to.zoom;
    const closer = Math.abs(Math.log(to.zoom / camera.zoom));
    if (this.flightPath || aside > 4 || closer > 0.02) this.flyTo(to, 700);
  }

  setPaint(paint: HivePaint) {
    this.paint = paint;
    this.wake();
    if (!this.data) return;
    this.kinds = this.data.kinds.map(paint.kind);
    this.colors = cellColors(this.data, this.kinds, this.light);
    this.renderer.upload({ color0: this.colors });
  }

  group(grouping: Grouping) {
    if (grouping === this.grouping) return;
    this.grouping = grouping;
    this.rearrange();
  }

  hide(hidden: ReadonlySet<string>) {
    if (hidden.size === this.hidden.size && [...hidden].every(kind => this.hidden.has(kind)))
      return;
    this.hidden = new Set(hidden);
    this.rearrange(this.selected && (this.data?.ids[this.selected.cell] ?? null));
  }

  setLight(light: Light) {
    if (light === this.light) return;
    this.light = light;
    if (!this.data || !this.now) return;
    const before = this.colors;
    this.colors = cellColors(this.data, this.kinds, light);
    this.renderer.upload({ color0: before, color1: withDelays(this.colors, this.now.home) });
    this.tween('shade', 700, () => this.renderer.upload({ color0: this.colors }));
  }

  /** Lights up only these cells, or all of them again with null. */
  find(matches: number[] | null) {
    if (matches === null && this.matches === null) return;
    this.stopReplay();
    const isNew = this.matches === null;
    this.matches = matches;
    this.relight(null);
    this.tween('marks', 500);
    if (isNew && !this.selected) this.goOut();
  }

  /** Back out to the whole map, where every match can be seen. */
  private goOut() {
    this.focused = null;
    this.relight(null);
    this.aimAt('whole');
    this.report();
  }

  /** Opens a memory: its links shoot out, and the map moves to show where they go. */
  open(id: string | null) {
    if (id !== null) this.stopReplay();
    const selected = this.selectionOf(id);
    if (selected?.cell === this.selected?.cell) return;
    this.selected = selected;
    this.relight(selected?.cell ?? null);
    if (selected) {
      this.tween('links', 900);
      this.aimAt('selected');
    } else if (this.matches) this.goOut();
    this.report();
  }

  private selectionOf(id: string | null): HiveView['selected'] {
    const cell = id === null ? undefined : this.places.get(id);
    if (cell === undefined || !this.now?.shown[cell]) return null;
    return { cell, related: this.related(cell) };
  }

  private letGo() {
    if (!this.selected) return;
    this.selected = null;
    this.options.onPick(null);
  }

  /** Goes to a project, whatever the map is grouped by, or back out to all of them. */
  visit(project: string | null) {
    this.group('project');
    this.focus(project);
  }

  /** Goes to a territory by its id, or back out to all of them. */
  focus(id: string | null) {
    const slot = this.now?.territories.findIndex(territory => territory.id === id) ?? -1;
    this.goTo(id === null || slot < 0 ? null : slot);
  }

  private goTo(slot: number | null) {
    this.focused = slot;
    this.letGo();
    this.relight(null);
    this.aimAt(slot === null ? 'whole' : 'focused');
    this.report();
  }

  /** Moves to the next territory that way: the keyboard's way around the map. */
  step(way: Point) {
    const territories = this.now?.territories ?? [];
    if (territories.length === 0) return;
    if (this.focused === null) {
      this.goTo(this.grouping === 'week' ? territories.length - 1 : 0);
      return;
    }
    const from = territories[this.focused];
    let best = { slot: -1, cost: Number.POSITIVE_INFINITY };
    territories.forEach(({ x, y }, slot) => {
      const ahead = (x - from.x) * way.x + (y - from.y) * way.y;
      const aside = Math.abs((x - from.x) * way.y - (y - from.y) * way.x);
      const cost = ahead + aside * 2;
      if (ahead > aside * 0.4 && cost < best.cost) best = { slot, cost };
    });
    if (best.slot >= 0) this.goTo(best.slot);
  }

  /** Picks the newest memory in the territory being looked at, or on the whole map. */
  openNewest() {
    const { focused, now } = this;
    const newest = this.timeline.order.findLast(
      index => focused === null || now?.home[index] === focused
    );
    if (newest !== undefined) this.options.onPick(this.data?.ids[newest] ?? null);
  }

  zoomBy(factor: number, at: Point = { x: this.width / 2, y: this.height / 2 }, ms = 260) {
    const { camera } = this;
    const zoom = clamp(camera.zoom * factor, this.whole().zoom * 0.6, NEAREST);
    const next = {
      zoom,
      x: camera.x + (at.x - this.width / 2) * (1 / camera.zoom - 1 / zoom),
      y: camera.y + (at.y - this.height / 2) * (1 / camera.zoom - 1 / zoom),
    };
    // The middle of a territory is hollow, and going into it would show nothing.
    if (factor > 1 && !this.shows(next)) return;
    this.aim = null;
    if (ms > 0) this.flyTo(next, ms);
    else {
      this.halt();
      this.camera = next;
      this.wake();
    }
    this.report();
  }

  /** Whether any cell is in the open part of the map from there. */
  private shows({ x, y, zoom }: Camera): boolean {
    const { now, width, height } = this;
    if (!now) return false;
    const { top, right, bottom, left } = this.options.margin(this.selected !== null);
    const minX = x + (left - width / 2) / zoom;
    const maxX = x + (width / 2 - right) / zoom;
    const minY = y + (top - height / 2) / zoom;
    const maxY = y + (height / 2 - bottom) / zoom;
    return now.shown.some((shown, index) => {
      const [atX, atY] = [now.x[index], now.y[index]];
      return shown === 1 && atX > minX && atX < maxX && atY > minY && atY < maxY;
    });
  }

  /** Grows the map again from the first thing that was saved. */
  replay() {
    if (!this.now || this.replaying || this.timeline.order.length === 0) return;
    this.letGo();
    this.focused = null;
    this.hovered = null;
    this.replaying = { start: performance.now() };
    this.relight(null);
    this.aimAt('whole');
    this.report();
  }

  stopReplay() {
    if (!this.replaying) return;
    this.replaying = null;
    const { waiting } = this;
    this.waiting = null;
    if (waiting) this.setData(waiting);
    if (this.matches) this.relight(null);
    this.report();
    this.wake();
  }

  // ----------------------------------------------------------------- buffers

  private arrangement(data: HiveData): Arrangement {
    const now = arrange(data, this.grouping, {
      hidden: this.hidden,
      aspect: clamp(this.width / this.height, 0.55, 2.1),
      kindRank: this.options.kindRank,
    });
    this.ties = new Map();
    this.birthsAt = new Map();
    this.timeline = timelineOf(data.born, now.shown);
    return now;
  }

  private uploadAll(data: HiveData, to: Arrangement, before?: Before) {
    // The new buffers already hold the light being changed to.
    this.tweens.delete('shade');
    this.colors = cellColors(data, this.kinds, this.light);
    const count = data.ids.length;
    const isLit = this.lighting();
    const from = new Float32Array(count * 2);
    const target = new Float32Array(count * 2);
    const show = new Float32Array(count * 4);
    const state = new Float32Array(count * 4);
    for (let index = 0; index < count; index++) {
      const was = before ? before.shown[index] === 1 : to.shown[index] === 1;
      const will = to.shown[index] === 1;
      const old = before && was ? before : to;
      const next = before && !will ? before : to;
      from[index * 2] = old.x[index];
      from[index * 2 + 1] = old.y[index];
      target[index * 2] = next.x[index];
      target[index * 2 + 1] = next.y[index];
      show[index * 4] = Number(was);
      show[index * 4 + 1] = Number(will);
      const home = to.territories[to.home[index]];
      if (home) {
        const reach = Math.hypot(to.x[index] - home.x, to.y[index] - home.y);
        show[index * 4 + 2] = clamp(reach / Math.max(1, home.outer * 1.16));
      }
      state[index * 4] = this.timeline.births[index];
      const lit = isLit(index) ? 1 : 0;
      state[index * 4 + 1] = before?.lit[index] ?? lit;
      state[index * 4 + 2] = lit;
    }
    this.state = state;
    this.tween('lit', 650);
    const color1 = withDelays(this.colors, to.home);
    this.renderer.upload({ from, to: target, color0: this.colors, color1, state, show }, count);
  }

  /** Moves every cell to where it now belongs, and keeps a memory open if asked to. */
  private rearrange(open: string | null = null) {
    this.stopReplay();
    const { data, now: before, state } = this;
    if (!data || !before) return;
    this.focused = null;
    this.now = this.arrangement(data);
    const kept = this.selectionOf(open);
    if (kept) this.selected = kept;
    else this.letGo();
    this.uploadAll(data, this.now, {
      ...before,
      lit: Uint8Array.from(before.shown, (_, index) => state[index * 4 + 2]),
    });
    this.tween('morph', 1500);
    this.aimAt(kept ? 'selected' : 'whole', 1300);
    this.report();
  }

  /** Sends the light out from a cell, or from the middle, to what should be lit. */
  private relight(origin: number | null) {
    const { now, state } = this;
    if (!now) return;
    const isLit = this.lighting();
    const center = origin === null ? this.camera : { x: now.x[origin], y: now.y[origin] };
    const reach = Math.max(this.width, this.height) / this.camera.zoom;
    for (let index = 0; index < now.x.length; index++) {
      state[index * 4 + 1] = state[index * 4 + 2];
      state[index * 4 + 2] = isLit(index) ? 1 : 0;
      state[index * 4 + 3] = clamp(
        Math.hypot(now.x[index] - center.x, now.y[index] - center.y) / reach
      );
    }
    this.renderer.upload({ state });
    this.tween('lit', 650);
  }

  private lighting(): (index: number) => boolean {
    const { selected, focused, now } = this;
    // A replay grows all of it, whatever was looked for before.
    const matches = this.replaying ? null : this.matches;
    if (selected) {
      const near = new Set([...selected.related, selected.cell]);
      return index => near.has(index);
    }
    if (matches) {
      const found = new Set(matches);
      return index => found.has(index);
    }
    return index => focused === null || now?.home[index] === focused;
  }

  /** What a cell is linked to, of what is on the map. */
  private related(cell: number): number[] {
    const { start, list } = this.neighbors;
    const near = new Set(list.subarray(start[cell], start[cell + 1]));
    return [...near].filter(other => other !== cell && this.now?.shown[other] === 1);
  }

  /** Links from one territory to the others, strongest first. */
  private tiesOf(territory: number): Tie[] {
    const { now, data } = this;
    if (!now || !data) return [];
    let ties = this.ties.get(territory);
    if (!ties) {
      const counts = new Map<number, number>();
      for (let pair = 0; pair < data.links.length; pair += 2) {
        const from = now.home[data.links[pair]];
        const to = now.home[data.links[pair + 1]];
        if (from === to || from < 0 || to < 0) continue;
        const other = from === territory ? to : to === territory ? from : -1;
        if (other >= 0) counts.set(other, (counts.get(other) ?? 0) + 1);
      }
      ties = [...counts]
        .map(([slot, count]) => ({ territory: slot, count }))
        .sort((a, b) => b.count - a.count);
      this.ties.set(territory, ties);
    }
    return ties;
  }

  // ------------------------------------------------------------------ camera

  private whole(): Camera {
    const { now, options } = this;
    return now
      ? viewOf(now.bounds, this.width, this.height, options.margin(false), 26)
      : this.camera;
  }

  private closeUp({ x, y, outer }: Territory): Camera {
    // A week stands on the ground line; everything else is around its middle.
    const isWeek = this.grouping === 'week';
    const box = {
      minX: x - outer,
      maxX: x + outer,
      minY: isWeek ? y - outer * 2 : y - outer,
      maxY: isWeek ? y : y + outer,
    };
    return viewOf(box, this.width, this.height, this.options.margin(false), 42);
  }

  /** A view with a cell and what it is linked to, close enough to be read. */
  private around({ cell, related }: { cell: number; related: number[] }): Camera {
    const { x, y } = this.now as Arrangement;
    const near = [cell, ...related.slice(0, 40)];
    const box = {
      minX: Math.min(...near.map(index => x[index])),
      maxX: Math.max(...near.map(index => x[index])),
      minY: Math.min(...near.map(index => y[index])),
      maxY: Math.max(...near.map(index => y[index])),
    };
    return viewOf(box, this.width, this.height, this.options.margin(true), 34);
  }

  private aimAt(aim: Aim, ms?: number) {
    this.aim = aim;
    const to = this.aimed();
    if (to) this.flyTo(to, ms);
  }

  /** Where the camera has to be for what it is aimed at. */
  private aimed(): Camera | null {
    const { aim, now, selected, focused } = this;
    if (!now || !aim) return null;
    if (aim === 'whole') return this.whole();
    if (aim === 'selected') return selected && this.around(selected);
    return focused === null ? null : this.closeUp(now.territories[focused]);
  }

  private flyTo(to: Camera, ms?: number) {
    this.drift = null;
    // Whatever was under the pointer is moving away from it.
    this.hovered = null;
    const path = flight(this.camera, to, this.width);
    this.flightPath = path;
    this.tween('camera', ms ?? clamp(path.length * 520, 350, 1500), () => {
      this.camera = to;
      this.flightPath = null;
    });
  }

  /** Stops the camera where it is. */
  private halt() {
    this.tweens.delete('camera');
    this.flightPath = null;
    this.drift = null;
  }

  private drag(by: Point) {
    this.overlay.style.cursor = 'grabbing';
    const { x, y, zoom } = this.camera;
    this.camera = { zoom, x: x - by.x / zoom, y: y - by.y / zoom };
    this.aim = null;
    this.hovered = null;
    this.report();
    this.wake();
  }

  private resize() {
    const { width, height } = this.stage.getBoundingClientRect();
    this.width = Math.max(1, width);
    this.height = Math.max(1, height);
    this.ratio = Math.min(2, window.devicePixelRatio || 1);
    for (const layer of [this.canvas, this.overlay]) {
      layer.width = Math.round(this.width * this.ratio);
      layer.height = Math.round(this.height * this.ratio);
    }
    const to = this.aimed();
    if (to) {
      this.halt();
      this.camera = to;
    }
    // A canvas that changes size is blank until it is drawn, so not a frame later.
    cancelAnimationFrame(this.frame);
    this.moved = true;
    this.tick(performance.now());
  }

  // -------------------------------------------------------------------- time

  private tween(name: Change, length: number, done?: () => void) {
    if (this.options.still) {
      this.tweens.delete(name);
      done?.();
    } else this.tweens.set(name, { start: performance.now(), length, done });
    this.wake();
  }

  private progress(name: Change, time: number): number {
    const tween = this.tweens.get(name);
    return tween ? clamp((time - tween.start) / tween.length) : 1;
  }

  /** Draws on the next frame. Marks alone can move without the cells. */
  private wake(cells = true) {
    if (cells) this.moved = true;
    if (this.frame === 0) this.frame = requestAnimationFrame(time => this.tick(time));
  }

  private tick(time: number) {
    this.frame = 0;
    if (this.flightPath) this.camera = this.flightPath.at(easeInOut(this.progress('camera', time)));
    if (this.drift) {
      const { x, y, zoom } = this.camera;
      this.camera = { zoom, x: x - this.drift.x / zoom, y: y - this.drift.y / zoom };
      this.drift = { x: this.drift.x * 0.92, y: this.drift.y * 0.92 };
      if (Math.hypot(this.drift.x, this.drift.y) < 0.3) this.drift = null;
    }
    const reached = this.replayedTo(time);
    if (reached !== null && reached >= 1.04) {
      this.stopReplay();
      return;
    }

    if (this.moved) this.drawCells(time, reached);
    this.moved = false;
    this.drawMarks(time, reached);
    if (reached !== null) this.report();

    for (const [name, tween] of this.tweens) {
      if (time - tween.start < tween.length) continue;
      this.tweens.delete(name);
      tween.done?.();
      this.moved = true;
    }
    this.landings = this.landings.filter(landing => isLanding(landing, time));
    if (this.tweens.size > 0 || this.replaying || this.drift || this.moved) this.wake();
    else if (this.landings.length > 0) this.wake(false);
    else if (!this.options.still && (hasRunners(this.selected) || this.tied())) this.wake(false);
  }

  /** How far a replay is, from 0 to 1, or null when there is none. */
  private replayedTo(time: number): number | null {
    return this.replaying && Math.max(0, (time - this.replaying.start) / REPLAY_MS);
  }

  private drawCells(time: number, reached: number | null) {
    this.renderer.draw({
      center: this.camera,
      zoom: this.camera.zoom,
      width: this.width,
      height: this.height,
      ratio: this.ratio,
      morph: this.progress('morph', time),
      shade: this.tweens.has('shade') ? this.progress('shade', time) : 0,
      lit: this.progress('lit', time),
      intro: this.progress('intro', time),
      replay: reached === null ? null : { now: reached, fresh: 0.018 },
      colors: this.paint.cells,
    });
  }

  private drawMarks(time: number, reached: number | null) {
    const { ctx, data, now } = this;
    ctx.setTransform(this.ratio, 0, 0, this.ratio, 0, 0);
    ctx.clearRect(0, 0, this.width, this.height);
    if (!data || !now) return;
    this.marks.paint(
      {
        time,
        still: this.options.still,
        data,
        now,
        camera: this.camera,
        width: this.width,
        height: this.height,
        kinds: this.kinds,
        colors: this.colors,
        isLit: index => this.state[index * 4 + 2] === 1,
        progress: {
          intro: this.progress('intro', time),
          morph: this.progress('morph', time),
          marks: this.progress('marks', time),
          links: this.progress('links', time),
        },
        counted: reached === null ? null : territory => this.countIn(territory, reached),
        hovered: this.hovered,
        focused: this.focused,
        selected: this.selected,
        matches: reached === null ? this.matches : null,
        landings: this.landings,
        tied: this.tied(),
      },
      this.paint.overlay
    );
  }

  /** How much of a territory a replay has reached. */
  private countIn(territory: number, reached: number): number {
    let births = this.birthsAt.get(territory);
    if (!births) {
      const { home } = this.now as Arrangement;
      const here = this.timeline.order.filter(index => home[index] === territory);
      births = Float32Array.from(here, index => this.timeline.births[index]);
      this.birthsAt.set(territory, births);
    }
    const sorted = births;
    return countUpTo(sorted.length, rank => sorted[rank], reached);
  }

  /** Far out, pointing at a territory shows what it has to do with the others. */
  private tied(): { from: number; ties: Tie[] } | null {
    const from = this.hovered?.territory ?? null;
    if (from === null || this.selected || this.replaying || this.focused !== null) return null;
    if (this.grouping === 'week' || this.camera.zoom >= PICKABLE) return null;
    const ties = this.tiesOf(from);
    return ties.length > 0 ? { from, ties } : null;
  }

  // ----------------------------------------------------------------- pointing

  private spot(at: Point): { cell: number | null; territory: number | null } {
    const { now, camera } = this;
    if (!now) return { cell: null, territory: null };
    const x = (at.x - this.width / 2) / camera.zoom + camera.x;
    const y = (at.y - this.height / 2) / camera.zoom + camera.y;
    const cell = now.at(x, y);
    if (cell !== null) return { cell, territory: now.home[cell] };
    if (now.grouping === 'week') return { cell, territory: null };
    const inside = now.territories.findIndex(
      place => Math.hypot(place.x - x, place.y - y) < place.outer * 0.95
    );
    return { cell, territory: inside < 0 ? null : inside };
  }

  private hover(at: Point | null) {
    if (this.replaying) return;
    const spot = at && this.spot(at);
    this.hovered = at && spot && spot.territory !== null ? { ...spot, at } : null;
    this.overlay.style.cursor = this.hovered ? 'pointer' : 'grab';
    this.report();
    this.wake(false);
  }

  /** Where words about it go: under a cell, or else at the pointer. */
  private beside({ cell, at }: { cell: number | null; at: Point }): Point {
    const { camera, now, width, height } = this;
    if (cell === null || !now || camera.zoom < PICKABLE) return at;
    const { x, y } = projector(camera, width, height)(now.x[cell], now.y[cell]);
    return { x, y: y + camera.zoom * 0.87 };
  }

  private press(at: Point) {
    if (this.replaying) return;
    const { cell, territory } = this.spot(at);
    if (cell !== null && (this.camera.zoom >= PICKABLE || this.selected)) {
      const isOpen = cell === this.selected?.cell;
      this.options.onPick(isOpen ? null : (this.data?.ids[cell] ?? null));
    } else if (territory === null) {
      if (this.selected) this.options.onPick(null);
      else this.goTo(null);
    }
    // Far out a click goes closer, until cells are big enough to pick.
    else if (territory !== this.focused) this.goTo(territory);
    else this.zoomBy(3.2, at, 520);
  }

  private report() {
    const { data, now, hovered, selected, focused, view } = this;
    const reached = this.replayedTo(performance.now());
    const territories = now?.territories ?? [];
    const spot = hovered && {
      cell: this.camera.zoom >= PICKABLE ? hovered.cell : null,
      territory: hovered.territory === null ? null : territories[hovered.territory],
      at: this.beside(hovered),
    };
    const place = focused === null ? null : territories[focused];
    const next: HiveView = {
      data,
      hovered: spot,
      selected,
      focused: !place
        ? null
        : view.focused?.territory === place
          ? view.focused
          : {
              territory: place,
              ties: this.tiesOf(focused as number).map(tie => territories[tie.territory]),
            },
      replay: reached === null || !data ? null : momentAt(this.timeline, data.born, reached),
      isWhole: this.aim === 'whole',
    };
    if (
      next.data === view.data &&
      next.selected === view.selected &&
      next.focused === view.focused &&
      next.isWhole === view.isWhole &&
      next.hovered === null &&
      view.hovered === null &&
      next.replay === null &&
      view.replay === null
    )
      return;
    this.view = next;
    this.options.onView(next);
  }
}

/** One tile per kind, eight across, for the shader to stamp on cells. */
function iconSheet(kinds: KindPaint[]): HTMLCanvasElement {
  const tile = ICON_TILE;
  // Room around each one, so that none shows at the edge of its neighbor.
  const inset = 8;
  const size = tile - inset * 2;
  const sheet = document.createElement('canvas');
  sheet.width = tile * 8;
  sheet.height = tile * 8;
  const ctx = sheet.getContext('2d');
  kinds.forEach(({ icon }, kind) => {
    if (!icon) return;
    const x = (kind % 8) * tile + inset;
    const y = Math.floor(kind / 8) * tile + inset;
    ctx?.drawImage(icon, x, y, size, size);
  });
  return sheet;
}
