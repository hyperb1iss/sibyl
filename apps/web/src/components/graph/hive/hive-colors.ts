import type { HiveData } from './hive-data';
import type { Rgb } from './hive-renderer';

/** What makes a cell bright: how new it is, or how often agents recall it. */
export type Light = 'newest' | 'recalled';

/** How a kind looks on the map. */
export interface KindPaint {
  bright: Rgb;
  /** The same hue in shadow. */
  shade: Rgb;
  icon: CanvasImageSource | null;
}

const DAY = 24 * 60 * 60 * 1000;

/**
 * Flat steps, so that neighbors read as one block and not as noise. Each is a
 * brightness at which ink or paper clears 4.5:1 on every kind's color.
 */
function levelOf(data: HiveData, index: number, light: Light, latest: number): number {
  if (light === 'newest') {
    const days = (latest - data.born[index]) / DAY;
    return days < 10 ? 1 : days < 35 ? 0.76 : days < 90 ? 0.56 : 0.2;
  }
  const times = data.recalled[index];
  return times === 0 ? 0.1 : times < 3 ? 0.3 : times < 10 ? 0.76 : 1;
}

/** Four bytes per cell: its color, then its kind. */
export function cellColors(data: HiveData, kinds: KindPaint[], light: Light): Uint8Array {
  const colors = new Uint8Array(data.ids.length * 4);
  const latest = data.born.reduce((most, born) => Math.max(most, born), 0);
  for (let index = 0; index < data.ids.length; index++) {
    const { bright, shade } = kinds[data.kind[index]];
    const level = levelOf(data, index, light, latest);
    for (let channel = 0; channel < 3; channel++) {
      const from = shade[channel];
      colors[index * 4 + channel] = Math.round((from + (bright[channel] - from) * level) * 255);
    }
    colors[index * 4 + 3] = data.kind[index];
  }
  return colors;
}

/** The same colors, with the moment each cell sets off in place of its kind. */
export function withDelays(colors: Uint8Array, home: Int32Array): Uint8Array {
  const out = colors.slice();
  for (let index = 0; index < home.length; index++) {
    const scatter = ((index * 2654435761) >>> 0) / 4294967296;
    const territory = (Math.max(0, home[index]) * 0.13) % 1;
    out[index * 4 + 3] = Math.round((territory * 0.5 + scatter * 0.5) * 255);
  }
  return out;
}

/** Whether light text reads better on a cell than ink does. The shader draws the same line. */
export function takesPaper(colors: Uint8Array, index: number): boolean {
  const [red, green, blue] = [0, 1, 2].map(channel => (colors[index * 4 + channel] / 255) ** 2.2);
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue <= 0.17;
}
