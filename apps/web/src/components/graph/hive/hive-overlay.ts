import type { Camera } from './hive-camera';

/** What the overlay writes and draws with, as canvas colors. */
export interface OverlayColors {
  page: string;
  text: string;
  muted: string;
  /** A title on a cell that is not lit. */
  quietText: string;
  ink: string;
  paper: string;
  selected: string;
}

export interface Point {
  x: number;
  y: number;
}

/** The hexagon every mark on the map is made of. */
export function traceCell(ctx: CanvasRenderingContext2D, x: number, y: number, radius: number) {
  for (let corner = 0; corner < 6; corner++) {
    const angle = (corner * Math.PI) / 3;
    const cornerX = x + radius * Math.cos(angle);
    const cornerY = y + radius * Math.sin(angle);
    if (corner === 0) ctx.moveTo(cornerX, cornerY);
    else ctx.lineTo(cornerX, cornerY);
  }
  ctx.closePath();
}

const MEASURE = 100;

/** Writes on the map in the brand's wide cut, and remembers how wide words are. */
export class Lettering {
  private readonly widths = new Map<string, number>();
  private readonly wraps = new Map<string, string[]>();

  constructor(
    private readonly ctx: CanvasRenderingContext2D,
    private readonly family: string
  ) {}

  private font(size: number, weight: number) {
    this.ctx.font = `${weight} ${size}px ${this.family}`;
    if ('fontStretch' in this.ctx)
      this.ctx.fontStretch = weight >= 700 ? 'expanded' : 'semi-expanded';
  }

  width(text: string, weight: number): number {
    const key = `${weight} ${text}`;
    let width = this.widths.get(key);
    if (width === undefined) {
      this.font(MEASURE, weight);
      width = this.ctx.measureText(text).width / MEASURE;
      this.widths.set(key, width);
    }
    return width;
  }

  /** Breaks text into lines of `room` ems, and cuts what is left after `most`. */
  wrap(text: string, weight: number, room: number, most: number): string[] {
    const key = `${room} ${most} ${text}`;
    const known = this.wraps.get(key);
    if (known) return known;
    const lines: string[] = [];
    let line = '';
    for (const word of text.split(/\s+/)) {
      const longer = line ? `${line} ${word}` : word;
      if (!line || this.width(longer, weight) <= room) {
        line = longer;
        continue;
      }
      lines.push(line);
      line = word;
    }
    lines.push(line);
    const cut = lines.length > most;
    const kept = lines.slice(0, most).map((full, index) => {
      let part = cut && index === most - 1 ? `${full}…` : full;
      while (part.length > 2 && this.width(part, weight) > room) part = `${part.slice(0, -2)}…`;
      return part;
    });
    this.wraps.set(key, kept);
    return kept;
  }

  write(
    text: string,
    x: number,
    y: number,
    { size, weight, color, halo }: { size: number; weight: number; color: string; halo?: string }
  ) {
    const { ctx } = this;
    this.font(size, weight);
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    if (halo) {
      ctx.lineJoin = 'round';
      ctx.lineWidth = Math.max(4, size * 0.32);
      ctx.strokeStyle = halo;
      ctx.strokeText(text, x, y);
    }
    ctx.fillStyle = color;
    ctx.fillText(text, x, y);
  }
}

/** Turns a place on the map into a place on the screen. */
export function projector(camera: Camera, width: number, height: number) {
  return (x: number, y: number): Point => ({
    x: (x - camera.x) * camera.zoom + width / 2,
    y: (y - camera.y) * camera.zoom + height / 2,
  });
}

/** The bend of a link: always to the same side, so there and back are two paths. */
function bend(from: Point, to: Point): Point {
  return {
    x: (from.x + to.x) / 2 - (to.y - from.y) * 0.18,
    y: (from.y + to.y) / 2 + (to.x - from.x) * 0.18,
  };
}

/** Draws the first `share` of a link, and reports where it has got to. */
export function drawLink(
  ctx: CanvasRenderingContext2D,
  from: Point,
  to: Point,
  share: number,
  { color, width }: { color: string; width: number }
): Point {
  const middle = bend(from, to);
  // The first part of a quadratic curve is itself one, with these controls.
  const near = { x: from.x + (middle.x - from.x) * share, y: from.y + (middle.y - from.y) * share };
  const far = { x: middle.x + (to.x - middle.x) * share, y: middle.y + (to.y - middle.y) * share };
  const tip = { x: near.x + (far.x - near.x) * share, y: near.y + (far.y - near.y) * share };
  ctx.beginPath();
  ctx.moveTo(from.x, from.y);
  ctx.quadraticCurveTo(near.x, near.y, tip.x, tip.y);
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.lineCap = 'butt';
  ctx.stroke();
  return tip;
}

/** A point along a whole link. */
export function alongLink(from: Point, to: Point, share: number): Point {
  const middle = bend(from, to);
  const rest = 1 - share;
  return {
    x: rest * rest * from.x + 2 * rest * share * middle.x + share * share * to.x,
    y: rest * rest * from.y + 2 * rest * share * middle.y + share * share * to.y,
  };
}
