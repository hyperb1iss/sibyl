'use client';

import type { MemoryScope } from '@/lib/api/memory';
import { readersShort } from './memory-words';

export type MemoryScopeFilter = 'all' | MemoryScope;

const SCOPES: MemoryScope[] = [
  'private',
  'delegated',
  'project',
  'team',
  'organization',
  'shared',
  'public',
];

interface MemoryScopeSwitcherProps {
  value: MemoryScopeFilter;
  onChange: (value: MemoryScopeFilter) => void;
  counts: Partial<Record<MemoryScopeFilter, number>>;
}

/** Narrows the timeline by who can read what it is about. Empty choices stay away. */
export function MemoryScopeSwitcher({ value, onChange, counts }: MemoryScopeSwitcherProps) {
  const present = SCOPES.filter(scope => counts[scope] || scope === value);
  // One group that holds everything is nothing to choose between.
  if (value === 'all' && present.length < 2 && counts[present[0]] === counts.all) return null;

  return (
    <fieldset>
      <legend className="mb-2 font-semibold">who can read it</legend>
      <div className="flex flex-wrap gap-1">
        {(['all', ...present] as const).map(scope => (
          <button
            key={scope}
            type="button"
            aria-pressed={scope === value}
            onClick={() => onChange(scope)}
            className={`flex min-h-11 items-center gap-2.5 px-4 font-semibold transition-colors duration-100 ${
              scope === value
                ? 'bg-fill-magenta text-fill-ink'
                : 'bg-sc-bg-elevated hover:bg-sc-bg-surface'
            }`}
          >
            <span>{scope === 'all' ? 'everything' : readersShort(scope)}</span>
            <span className={scope === value ? '' : 'text-sc-fg-muted'}>{counts[scope] ?? 0}</span>
          </button>
        ))}
      </div>
    </fieldset>
  );
}
