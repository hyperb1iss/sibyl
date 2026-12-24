import type { Camera } from './hive-camera';
import { type KindPaint, takesPaper } from './hive-colors';
import type { HiveData } from './hive-data';
import type { Arrangement, Territory } from './hive-layout';
import {
  alongLink,
  drawLink,
  Lettering,
  type OverlayColors,
  type Point,
  projector,
  traceCell,
} from './hive-overlay';
import type { Rgb } from './hive-renderer';

/** From this many pixels a cell is big enough to be picked on its own. */
export const PICKABLE = 7;
/** From this many pixels its title fits inside, at a size that can be read. */
const TITLED = 88;
/** Nothing on the map is written smaller. */
const SMALLEST = 15;
const LANDING_MS = 1800;
const FALL_MS = 420;

/** One moment of the map, as the marks over its cells need it. */
export interface HiveScene {
  time: number;
  still: boolean;
  data: HiveData;
  now: Arrangement;
  camera: Camera;
  width: number;
  height: number;
  kinds: KindPaint[];
  /** Four bytes per cell, color first. */
  colors: Uint8Array;
  isLit: (index: number) => boolean;
  /** How far each change has got, from 0 to 1. */
  progress: { intro: number; morph: number; marks: number; links: number };
  /** How much of each territory a replay has reached, or null outside one. */
  counted: ((territory: number) => number) | null;
  hovered: { cell: number | null; territory: number | null } | null;
  focused: number | null;
  selected: { cell: number; related: number[] } | null;
  matches: number[] | null;
  landings: Landing[];
  /** The territory whose links to the others are drawn, strongest first. */
  tied: { from: number; ties: Tie[] } | null;
}

export interface Landing {
  index: number;
  start: number;
}

export interface Tie {
  territory: number;
  count: number;
}

type Place = (x: number, y: number) => Point;

interface Block {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

const touches = (a: Block, b: Block) =>
  a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;

const clamp = (value: number, low = 0, high = 1) => Math.min(high, Math.max(low, value));
const easeInOut = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2);
const easeOut = (t: number) => 1 - (1 - t) ** 3;
const pop = (t: number) => 1 + 2.7 * (t - 1) ** 3 + 1.7 * (t - 1) ** 2;
const css = (color: Rgb) => `rgb(${color.map(part => Math.round(part * 255)).join(' ')})`;

/** Sparks run along links while there are few enough to follow. */
export const hasRunners = (selected: HiveScene['selected']) =>
  selected !== null && selected.related.length > 0 && selected.related.length <= 60;

export const isLanding = ({ start }: Landing, time: number) => time - start < LANDING_MS;

/** Everything drawn over the cells: names, titles, links and what is picked. */
export class HiveMarks {
  private readonly letters: Lettering;

  constructor(
    private readonly ctx: CanvasRenderingContext2D,
    family: string
  ) {
    this.letters = new Lettering(ctx, family);
  }

  paint(scene: HiveScene, colors: OverlayColors) {
    const { progress } = scene;
    const place = projector(scene.camera, scene.width, scene.height);
    if (scene.tied) this.paintTies(scene, colors, place);
    const named = clamp((progress.morph - 0.6) / 0.4) * clamp((progress.intro - 0.45) / 0.4);
    if (named > 0) {
      if (scene.now.grouping === 'week') this.paintMonths(scene, colors, place, named);
      else this.paintNames(scene, colors, place, named);
    }
    if (progress.morph < 1) return;
    if (scene.camera.zoom > TITLED && !scene.counted) this.paintTitles(scene, colors, place);
    if (scene.matches && !scene.selected) this.paintMatches(scene, colors, place, scene.matches);
    if (scene.selected) this.paintSelection(scene, colors, place, scene.selected);
    this.paintHover(scene, colors, place);
    for (const landing of scene.landings) this.paintLanding(scene, colors, place, landing);
  }

  private paintNames(scene: HiveScene, colors: OverlayColors, place: Place, alpha: number) {
    const { now, camera, width, height, counted, focused, hovered, selected } = scene;
    // The biggest come first, and a name that would touch one of theirs is left out.
    const written: Block[] = [];
    now.territories.forEach((territory, slot) => {
      const { x, y } = place(territory.x, territory.y);
      const outer = territory.outer * camera.zoom;
      if (x + outer < 0 || x - outer > width || y + outer < 0 || y - outer > height) return;
      const count = counted ? counted(slot) : territory.count;
      if (count === 0) return;
      const away = selected !== null || (focused !== null && focused !== slot);
      this.ctx.globalAlpha = alpha * (away ? 0.4 : 1);

      const nameWidth = this.letters.width(territory.name, 800);
      const hole = territory.hole * camera.zoom;
      const size = Math.min((hole * 1.62) / Math.max(2.4, nameWidth), hole * 0.42, 44);
      if (size >= SMALLEST) {
        const withCount = size >= 18;
        this.letters.write(territory.name, x, y - (withCount ? size * 0.42 : 0), {
          size,
          weight: 800,
          color: colors.text,
        });
        if (withCount) {
          this.letters.write(count.toLocaleString('en-US'), x, y + size * 0.62, {
            size: Math.max(SMALLEST, size * 0.56),
            weight: 600,
            color: colors.muted,
          });
        }
        return;
      }
      const wide = nameWidth * SMALLEST + 16;
      const isWide = outer * 2 >= wide;
      // In the middle while that covers no more than the oldest rings.
      const below = outer * 1.2 < wide && hasRoomBelow(scene, territory, nameWidth);
      if (hovered?.territory !== slot && !below && !isWide) return;
      const middle = isWide && !below ? y : y + outer * 1.05 + 11;
      const block = {
        left: x - wide / 2,
        right: x + wide / 2,
        top: middle - 12,
        bottom: middle + 12,
      };
      if (written.some(other => touches(block, other))) return;
      written.push(block);
      this.ctx.fillStyle = colors.page;
      if (middle === y) this.ctx.fillRect(block.left, block.top, wide, 24);
      this.letters.write(territory.name, x, middle, {
        size: SMALLEST,
        weight: 700,
        color: colors.text,
        halo: middle === y ? undefined : colors.page,
      });
    });
    this.ctx.globalAlpha = 1;
  }

  private paintMonths({ now }: HiveScene, colors: OverlayColors, place: Place, alpha: number) {
    this.ctx.globalAlpha = alpha;
    let last = '';
    let edge = Number.NEGATIVE_INFINITY;
    for (const { id, x: left } of now.territories) {
      const month = new Date(id)
        .toLocaleDateString('en-US', { month: 'long', timeZone: 'UTC' })
        .toLowerCase();
      if (month === last) continue;
      last = month;
      const { x, y } = place(left, 3.5);
      const width = this.letters.width(month, 700) * 15;
      if (x - width / 2 < edge + 12) continue;
      edge = x + width / 2;
      this.letters.write(month, x, y + 12, { size: 15, weight: 700, color: colors.muted });
    }
    this.ctx.globalAlpha = 1;
  }

  private paintTitles(scene: HiveScene, colors: OverlayColors, place: Place) {
    const { now, data, camera } = scene;
    const { zoom } = camera;
    const size = Math.min(zoom * 0.17, 21);
    this.ctx.globalAlpha = clamp((zoom - TITLED) / 8);
    eachVisible(scene, index => {
      const { x, y } = place(now.x[index], now.y[index]);
      const lines = this.letters.wrap(data.names[index], 600, 7.6, 3);
      const color = scene.isLit(index)
        ? takesPaper(scene.colors, index)
          ? colors.paper
          : colors.ink
        : colors.quietText;
      lines.forEach((line, row) => {
        const down = 0.12 + row * 0.2 - (lines.length - 1) * 0.03;
        this.letters.write(line, x, y + down * zoom, { size, weight: 600, color });
      });
    });
    this.ctx.globalAlpha = 1;
  }

  /** A cell drawn big enough to be seen from any distance. */
  private paintMark(
    { data, kinds }: HiveScene,
    colors: OverlayColors,
    index: number,
    at: Point,
    radius: number,
    outline: string | null = null
  ) {
    if (radius < 1) return;
    const { bright, icon } = kinds[data.kind[index]];
    if (outline) {
      this.fillCell(at, radius + 6, outline);
      this.fillCell(at, radius + 2.5, colors.page);
    } else this.fillCell(at, radius + 3, colors.page);
    this.fillCell(at, radius, css(bright));
    if (icon && radius >= 9) {
      const size = radius * 1.05;
      this.ctx.drawImage(icon, at.x - size / 2, at.y - size / 2, size, size);
    }
  }

  private fillCell({ x, y }: Point, radius: number, color: string) {
    this.ctx.beginPath();
    traceCell(this.ctx, x, y, radius);
    this.ctx.fillStyle = color;
    this.ctx.fill();
  }

  private strokeCell({ x, y }: Point, radius: number, color: string, width: number) {
    this.ctx.beginPath();
    traceCell(this.ctx, x, y, radius);
    this.ctx.strokeStyle = color;
    this.ctx.lineWidth = width;
    this.ctx.stroke();
  }

  /** A few matches in a big hive would be specks, so far out they are drawn larger. */
  private paintMatches(scene: HiveScene, colors: OverlayColors, place: Place, matches: number[]) {
    const { now, camera, progress } = scene;
    const radius = matches.length > 60 ? 7 : 11;
    if (matches.length > 160 || camera.zoom >= radius) return;
    matches.forEach((index, order) => {
      if (!now.shown[index]) return;
      const grown = pop(clamp(progress.marks * 2 - order / matches.length));
      this.paintMark(scene, colors, index, place(now.x[index], now.y[index]), radius * grown);
    });
  }

  private paintSelection(
    scene: HiveScene,
    colors: OverlayColors,
    place: Place,
    { cell, related }: { cell: number; related: number[] }
  ) {
    const { ctx } = this;
    const { now, data, kinds, camera, progress, time, still } = scene;
    const from = place(now.x[cell], now.y[cell]);
    const near = related.slice(0, 120).map((index, order, all) => ({
      index,
      at: place(now.x[index], now.y[index]),
      reached: easeOut(clamp(progress.links * 1.8 - (order / all.length) * 0.8)),
    }));
    for (const { index, at, reached } of near) {
      const color = css(kinds[data.kind[index]].bright);
      drawLink(ctx, from, at, reached, { color: colors.page, width: 7 });
      drawLink(ctx, from, at, reached, { color, width: 3 });
    }
    if (!still && hasRunners(scene.selected)) {
      near.forEach(({ at, reached }, order) => {
        if (reached === 1)
          this.fillCell(alongLink(from, at, (time / 1600 + order * 0.37) % 1), 5, colors.text);
      });
    }
    const radius = clamp(camera.zoom * 1.3, 13, 60);
    if (camera.zoom < radius) {
      for (const { index, at, reached } of near) {
        const arrived = clamp((reached - 0.8) / 0.2);
        if (arrived > 0) this.paintMark(scene, colors, index, at, radius * pop(arrived));
      }
    }
    if (camera.zoom < 48)
      this.paintMark(scene, colors, cell, from, Math.max(18, radius * 1.25), colors.selected);
    else this.strokeCell(from, camera.zoom * 1.02, colors.selected, 6);
  }

  private paintHover(scene: HiveScene, colors: OverlayColors, place: Place) {
    const { hovered, now, camera, selected } = scene;
    const cell = hovered?.cell ?? null;
    if (cell === null || cell === selected?.cell || camera.zoom < PICKABLE) return;
    const width = clamp(camera.zoom * 0.09, 2.5, 5);
    this.strokeCell(place(now.x[cell], now.y[cell]), camera.zoom * 1.02, colors.text, width);
  }

  /** Something new comes down from above the map and sends a ring out where it lands. */
  private paintLanding(
    scene: HiveScene,
    colors: OverlayColors,
    place: Place,
    { index, start }: Landing
  ) {
    const { now, camera, data, kinds } = scene;
    const age = scene.time - start;
    if (age < 0 || !now.shown[index]) return;
    const at = place(now.x[index], now.y[index]);
    const size = Math.max(camera.zoom, 8);
    if (age < FALL_MS) {
      const height = 1 - easeInOut(age / FALL_MS);
      const above = { x: at.x, y: at.y - height * 260 };
      this.paintMark(scene, colors, index, above, size * (1 + height * 4));
      return;
    }
    const since = age - FALL_MS;
    const color = css(kinds[data.kind[index]].bright);
    for (const wave of [0, 0.18, 0.36]) {
      const spread = since / 1100 - wave;
      if (spread <= 0 || spread >= 1) continue;
      this.strokeCell(at, size + easeOut(spread) * 90, color, 6 * (1 - spread));
    }
    this.paintMark(scene, colors, index, at, size * (1 + 0.6 * (1 - clamp(since / 900))));
  }

  private paintTies(scene: HiveScene, colors: OverlayColors, place: Place) {
    const { now, tied, time, still } = scene;
    if (!tied) return;
    const start = now.territories[tied.from];
    const most = tied.ties[0]?.count ?? 1;
    for (const { territory, count } of tied.ties.slice(0, 14)) {
      const other = now.territories[territory];
      // From rim to rim, so that no link runs through a name.
      const apart = Math.hypot(other.x - start.x, other.y - start.y);
      const wayX = (other.x - start.x) / apart;
      const wayY = (other.y - start.y) / apart;
      const from = place(start.x + wayX * start.outer * 0.92, start.y + wayY * start.outer * 0.92);
      const to = place(other.x - wayX * other.outer * 0.8, other.y - wayY * other.outer * 0.8);
      const width = 2 + 7 * Math.sqrt(count / most);
      drawLink(this.ctx, from, to, 1, { color: colors.page, width: width + 6 });
      drawLink(this.ctx, from, to, 1, { color: colors.text, width });
      if (still) continue;
      for (let bead = 0; bead < 3; bead++) {
        const at = alongLink(from, to, (time / 2600 + bead / 3 + territory * 0.21) % 1);
        this.fillCell(at, width * 0.8 + 3, colors.text);
      }
    }
  }
}

/** Whether a name under a small territory would sit on open ground. */
function hasRoomBelow(
  { now, camera: { zoom } }: HiveScene,
  { x, y, outer }: Territory,
  nameWidth: number
): boolean {
  const width = nameWidth * SMALLEST;
  if (outer * zoom * 2 < width * 0.55) return false;
  const line = y + outer * 1.05 + 11 / zoom;
  for (let step = -4; step <= 4; step++) {
    const at = x + ((step / 8) * (width + 8)) / zoom;
    if (now.at(at, line) !== null || now.at(at, line + 6 / zoom) !== null) return false;
  }
  return true;
}

function eachVisible({ now, camera, width, height }: HiveScene, visit: (index: number) => void) {
  const { x, y, zoom } = camera;
  const halfX = width / 2 / zoom + 1;
  const halfY = height / 2 / zoom + 1;
  const seen = new Set<number>();
  for (let column = Math.floor((x - halfX) / 1.5); column <= (x + halfX) / 1.5; column++) {
    for (let row = y - halfY; row <= y + halfY; row += Math.sqrt(3)) {
      const index = now.at(column * 1.5, row);
      if (index === null || seen.has(index)) continue;
      seen.add(index);
      visit(index);
    }
  }
}
