'use client';

import { pluralKind } from '@/components/entities/kinds';
import { KindHex } from '@/components/ui/kind-hex';
import { getEntityFill, getEntityLabel } from '@/lib/constants/entities';
import type { Light } from './hive/hive-colors';

const LIGHTS: { light: Light; word: string }[] = [
  { light: 'newest', word: 'newest' },
  { light: 'recalled', word: 'most used' },
];

interface MapKindsProps {
  /** Every kind on the map, the biggest first. */
  kinds: { kind: string; count: number }[];
  picked: ReadonlySet<string>;
  onPick: (picked: ReadonlySet<string>) => void;
  /** What the map leaves out until it is asked for, or null when there is none. */
  extra: { kinds: string[]; count: number; shown: boolean; onToggle: () => void } | null;
  light: Light;
  onLight: (light: Light) => void;
}

/** What the colors stand for, and what makes a cell bright. Picking a kind lights only that. */
export function MapKinds({ kinds, picked, onPick, extra, light, onLight }: MapKindsProps) {
  const toggle = (kind: string) => {
    const next = new Set(picked);
    if (!next.delete(kind)) next.add(kind);
    onPick(next);
  };

  return (
    <div className="flex flex-col gap-0.5 bg-sc-bg-dark">
      <div role="group" aria-label="Brightest" className="mb-1.5 grid grid-cols-2 gap-0.5">
        {LIGHTS.map(option => (
          <button
            key={option.light}
            type="button"
            aria-pressed={option.light === light}
            onClick={() => onLight(option.light)}
            className={`min-h-11 px-2 font-semibold whitespace-nowrap transition-colors duration-100 ${
              option.light === light
                ? 'bg-fill-magenta text-fill-ink'
                : 'bg-sc-bg-elevated hover:bg-sc-bg-surface'
            }`}
          >
            {option.word}
          </button>
        ))}
      </div>
      {kinds.map(({ kind, count }) => {
        const isPicked = picked.has(kind);
        return (
          <button
            key={kind}
            type="button"
            aria-pressed={isPicked}
            onClick={() => toggle(kind)}
            className={`flex min-h-11 items-center gap-3 px-3 text-left font-semibold -outline-offset-3 transition-colors duration-100 ${
              isPicked ? getEntityFill(kind) : 'bg-sc-bg-elevated hover:bg-sc-bg-surface'
            }`}
          >
            <KindHex type={kind} size="xs" onFill={isPicked} labelled={false} />
            <span className="min-w-0 flex-1 truncate">{getEntityLabel(kind)}</span>
            <span className="font-extrabold font-widest">{count.toLocaleString('en-US')}</span>
          </button>
        );
      })}
      {extra && (
        <button
          type="button"
          aria-pressed={extra.shown}
          onClick={extra.onToggle}
          className="min-h-11 bg-sc-bg-dark px-3 text-left font-semibold underline underline-offset-4 -outline-offset-3 hover:bg-sc-bg-elevated"
        >
          {extra.shown
            ? `leave ${extra.kinds.map(pluralKind).join(' and ')} out`
            : `add ${extra.count.toLocaleString('en-US')} ${extra.kinds.map(pluralKind).join(' and ')}`}
        </button>
      )}
    </div>
  );
}
