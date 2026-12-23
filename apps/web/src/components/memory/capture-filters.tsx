'use client';

import { useId } from 'react';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { getEntityLabel } from '@/lib/constants/entities';
import { cameFrom } from './memory-words';

export type LinkFilter = 'all' | 'linked' | 'unlinked';
export type StateFilter = 'all' | 'pending' | 'deferred' | 'archived';

const LINK_OPTIONS: { value: LinkFilter; label: string }[] = [
  { value: 'all', label: 'either' },
  { value: 'linked', label: 'yes' },
  { value: 'unlinked', label: 'not yet' },
];

const STATE_OPTIONS: { value: StateFilter; label: string }[] = [
  { value: 'all', label: 'any' },
  { value: 'pending', label: 'saved' },
  { value: 'deferred', label: 'put off' },
  { value: 'archived', label: 'archived' },
];

export interface CaptureFilterState {
  link: LinkFilter;
  state: StateFilter;
  surface: string;
  kind: string;
}

function Choice<T extends string>({
  legend,
  options,
  value,
  onChange,
}: {
  legend: string;
  options: { value: T; label: string }[];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <fieldset>
      <legend className="mb-2 font-semibold">{legend}</legend>
      <div className="flex flex-wrap gap-1">
        {options.map(option => (
          <button
            key={option.value}
            type="button"
            aria-pressed={value === option.value}
            onClick={() => onChange(option.value)}
            className={`min-h-11 px-4 font-semibold transition-colors duration-100 ${
              value === option.value
                ? 'bg-fill-magenta text-fill-ink'
                : 'bg-sc-bg-highlight hover:bg-sc-bg-surface'
            }`}
          >
            {option.label}
          </button>
        ))}
      </div>
    </fieldset>
  );
}

function Pick({
  label,
  anyLabel,
  options,
  value,
  onChange,
}: {
  label: string;
  anyLabel: string;
  options: { value: string; label: string }[];
  value: string;
  onChange: (value: string) => void;
}) {
  const id = useId();
  return (
    <div>
      <label htmlFor={id} className="mb-2 block font-semibold">
        {label}
      </label>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger id={id}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="all">{anyLabel}</SelectItem>
          {options.map(option => (
            <SelectItem key={option.value} value={option.value}>
              {option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

/** Everything the list of notes can be narrowed by, apart from the words in them. */
export function CaptureFilters({
  id,
  filters,
  surfaces,
  kinds,
  onChange,
}: {
  id: string;
  filters: CaptureFilterState;
  surfaces: string[];
  kinds: string[];
  onChange: (changes: Partial<CaptureFilterState>) => void;
}) {
  return (
    <div
      id={id}
      className="mb-1 grid gap-x-10 gap-y-6 bg-sc-bg-elevated px-5.5 py-6 sm:grid-cols-2 xl:grid-cols-[auto_auto_1fr_1fr]"
    >
      <Choice
        legend="became a memory"
        options={LINK_OPTIONS}
        value={filters.link}
        onChange={link => onChange({ link })}
      />
      <Choice
        legend="state"
        options={STATE_OPTIONS}
        value={filters.state}
        onChange={state => onChange({ state })}
      />
      <Pick
        label="came from"
        anyLabel="anywhere"
        options={surfaces.map(value => ({ value, label: cameFrom(value) }))}
        value={filters.surface}
        onChange={surface => onChange({ surface })}
      />
      <Pick
        label="kind"
        anyLabel="any kind"
        options={kinds.map(value => ({ value, label: getEntityLabel(value) }))}
        value={filters.kind}
        onChange={kind => onChange({ kind })}
      />
    </div>
  );
}
