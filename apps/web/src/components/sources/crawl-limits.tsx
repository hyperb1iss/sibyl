'use client';

import { useId } from 'react';
import { Label, Textarea } from '@/components/ui/input';

export interface CrawlLimits {
  depth: number;
  /** Patterns, one a line. */
  only: string;
  skip: string;
}

export const DEFAULT_LIMITS: CrawlLimits = { depth: 3, only: '', skip: '' };

const DEPTHS = [1, 2, 3, 4, 5];

/** How much of a site to read. */
export function CrawlLimitFields({
  limits,
  onChange,
}: {
  limits: CrawlLimits;
  onChange: (changes: Partial<CrawlLimits>) => void;
}) {
  const id = useId();
  return (
    <>
      <fieldset>
        <legend className="mb-2 font-semibold">how many links deep to go</legend>
        <div className="flex gap-1">
          {DEPTHS.map(depth => (
            <button
              key={depth}
              type="button"
              aria-pressed={limits.depth === depth}
              onClick={() => onChange({ depth })}
              className={`size-12 text-lg font-extrabold font-widest transition-colors duration-100 ${
                limits.depth === depth
                  ? 'bg-fill-magenta text-fill-ink'
                  : 'bg-sc-bg-highlight hover:bg-sc-bg-surface'
              }`}
            >
              {depth}
            </button>
          ))}
        </div>
      </fieldset>
      <div>
        <Label
          htmlFor={`${id}-only`}
          description="One pattern a line. Leave it empty to read any page."
        >
          only read pages like
        </Label>
        <Textarea
          id={`${id}-only`}
          monospace
          rows={3}
          placeholder={'/docs/*\n/guide/*'}
          value={limits.only}
          onChange={event => onChange({ only: event.target.value })}
        />
      </div>
      <div>
        <Label htmlFor={`${id}-skip`} description="One pattern a line.">
          skip pages like
        </Label>
        <Textarea
          id={`${id}-skip`}
          monospace
          rows={3}
          placeholder={'/changelog/*\n/blog/*'}
          value={limits.skip}
          onChange={event => onChange({ skip: event.target.value })}
        />
      </div>
    </>
  );
}
