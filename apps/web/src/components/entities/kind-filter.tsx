'use client';

import { useState } from 'react';
import { EntityIcon } from '@/components/ui/entity-icon';
import { getEntityFill, getEntityLabel } from '@/lib/constants/entities';
import { countOfKind, type KindCount, pluralKind } from './kinds';

/** Enough for one row on a wide screen. */
const SHOWN = 6;

interface KindFilterProps {
  memories: KindCount[];
  work: KindCount[];
  selected: string | undefined;
  /** Off when the counts would not match the list below. */
  showCounts: boolean;
  onSelect: (kind: string | null) => void;
}

/** What there is, by kind. Each block narrows the list below to its own. */
export function KindFilter({ memories, work, selected, showCounts, onSelect }: KindFilterProps) {
  const overflowing = memories.length > SHOWN;
  const [expanded, setExpanded] = useState(false);
  const selectedIsHidden =
    overflowing && memories.slice(SHOWN - 1).some(({ kind }) => kind === selected);
  const open = expanded || selectedIsHidden;
  const shown = overflowing && !open ? memories.slice(0, SHOWN - 1) : memories;
  const hiddenCount = memories.length - shown.length;
  const block = `flex flex-col justify-between gap-3 px-4.5 pt-4 pb-3.5 text-left transition-colors duration-100 ${showCounts ? 'min-h-26' : 'min-h-24'}`;

  return (
    <div>
      <div className="grid grid-cols-2 gap-1 sm:grid-cols-3 lg:grid-cols-6">
        {shown.map(({ kind, count }) => {
          const active = selected === kind;
          return (
            <button
              key={kind}
              type="button"
              aria-pressed={active}
              onClick={() => onSelect(active ? null : kind)}
              className={`${block} ${
                selected && !active
                  ? 'bg-sc-bg-elevated hover:bg-sc-bg-surface'
                  : `${getEntityFill(kind)} hover:bg-fill-paper`
              }`}
            >
              <span className="flex items-center justify-between gap-2 text-4xl leading-none font-extrabold font-widest">
                {showCounts && count.toLocaleString('en-US')}
                <EntityIcon type={kind} size={26} className="shrink-0" />
              </span>
              <span className="text-lg leading-tight font-bold font-wide break-words">
                {showCounts && count === 1 ? getEntityLabel(kind) : pluralKind(kind)}
              </span>
            </button>
          );
        })}
        {overflowing && !selectedIsHidden && (
          <button
            type="button"
            aria-expanded={open}
            onClick={() => setExpanded(value => !value)}
            className={`${block} bg-sc-bg-elevated hover:bg-sc-bg-surface`}
          >
            {!open && showCounts && (
              <span className="text-4xl leading-none font-extrabold font-widest">
                {hiddenCount}
              </span>
            )}
            <span className="mt-auto text-lg leading-tight font-bold font-wide">
              {open ? 'fewer kinds' : 'more kinds'}
            </span>
          </button>
        )}
      </div>

      {work.length > 0 && (
        <div className="mt-3 flex flex-wrap items-center gap-x-5 text-lg text-sc-fg-muted">
          <span>and the work itself:</span>
          {work.map(({ kind, count }) => {
            const active = selected === kind;
            return (
              <button
                key={kind}
                type="button"
                aria-pressed={active}
                onClick={() => onSelect(active ? null : kind)}
                className={`min-h-11 ${
                  active
                    ? `px-3.5 font-bold ${getEntityFill(kind)}`
                    : 'underline underline-offset-4 hover:text-sc-fg-primary'
                }`}
              >
                {showCounts ? countOfKind(kind, count) : pluralKind(kind)}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
