import { createElement } from 'react';
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import { entityIcon } from '@/components/ui/entity-icon';
import { ENTITY_TYPES, getEntityHex, getEntityShade } from '@/lib/constants/entities';
import type { Theme } from '@/lib/theme';
import type { HivePaint } from './hive/hive';
import type { Rgb } from './hive/hive-renderer';

export type KindIcons = ReadonlyMap<string, CanvasImageSource>;

const MAGENTA = '#e135ff';
const INK = '#07050d';
const PAPER = '#f4f0ff';
const MUTED = '#b3a8cf';

/** Theme colors as hex: a canvas cannot read CSS variables. */
const GROUND: Record<
  Theme,
  { page: string; plate: string; quiet: string; text: string; muted: string }
> = {
  neon: { page: INK, plate: INK, quiet: '#1b1330', text: PAPER, muted: MUTED },
  dawn: {
    page: '#f3eeff',
    plate: '#120a24',
    quiet: '#2c1f4d',
    text: '#120a24',
    muted: '#574a78',
  },
};

/**
 * Old tasks fill the biggest blocks on the map, and the orange that yellow
 * turns to in shadow is the color of an epic. Here it stays yellow.
 */
const YELLOW = getEntityHex('task');
const YELLOW_SHADE = '#c08a10';

/** The order of colors around a ring, so that neighbors never look alike. */
const RANKED = ['task', 'epic', 'idea', 'decision', 'artifact', 'procedure', 'pattern', 'rule'].map(
  getEntityHex
);

export function kindRank(kind: string): number {
  const hue = RANKED.indexOf(getEntityHex(kind));
  const place = (ENTITY_TYPES as readonly string[]).indexOf(kind);
  // Plain notes and topics come last, whatever there is of them.
  return (hue < 0 ? RANKED.length : hue) * 100 + (place < 0 ? 99 : place);
}

function rgb(hex: string): Rgb {
  const at = (start: number) => Number.parseInt(hex.slice(start, start + 2), 16) / 255;
  return [at(1), at(3), at(5)];
}

export function hivePaint(theme: Theme, icons: KindIcons): HivePaint {
  const { page, plate, quiet, text, muted } = GROUND[theme];
  return {
    kind: kind => {
      const bright = getEntityHex(kind);
      return {
        bright: rgb(bright),
        shade: rgb(bright === YELLOW ? YELLOW_SHADE : getEntityShade(kind)),
        icon: icons.get(kind) ?? icons.get('') ?? null,
      };
    },
    cells: {
      page: rgb(page),
      plate: rgb(plate),
      quiet: rgb(quiet),
      ink: rgb(INK),
      paper: rgb(PAPER),
    },
    overlay: { page, text, muted, quietText: MUTED, ink: INK, paper: PAPER, selected: MAGENTA },
  };
}

/** Draws every kind's icon once, in ink, as pictures a canvas can use. */
export async function loadKindIcons(): Promise<KindIcons> {
  const kinds = [...ENTITY_TYPES, ''];
  const host = document.createElement('div');
  const root = createRoot(host);
  const look = {
    width: 96,
    height: 96,
    strokeWidth: 2.2,
  };
  flushSync(() =>
    root.render(kinds.map(kind => createElement(entityIcon(kind), { key: kind, ...look })))
  );
  const sources = [...host.children].map(svg =>
    new XMLSerializer().serializeToString(svg).replaceAll('currentColor', INK)
  );
  root.unmount();
  const pictures = await Promise.all(
    sources.map(async source => {
      const picture = new Image();
      picture.src = `data:image/svg+xml,${encodeURIComponent(source)}`;
      await picture.decode();
      return picture;
    })
  );
  return new Map(kinds.map((kind, index) => [kind, pictures[index]]));
}
