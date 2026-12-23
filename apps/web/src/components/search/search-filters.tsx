'use client';

import { type ReactNode, useId, useState } from 'react';
import { readersShort } from '@/components/memory/memory-words';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { MemoryScope } from '@/lib/api';
import { getEntityFill, getEntityLabel } from '@/lib/constants/entities';
import { TASK_STATUS_CONFIG, TASK_STATUSES } from '@/lib/constants/tasks';
import {
  countFilters,
  daysAgo,
  type FilterKey,
  ID_FILTERS,
  MODE_FILTERS,
  type SearchMode,
} from './search-params';

const SCOPES: MemoryScope[] = [
  'private',
  'delegated',
  'project',
  'team',
  'organization',
  'shared',
  'public',
];

const LANGUAGES = [
  'python',
  'typescript',
  'javascript',
  'rust',
  'go',
  'java',
  'ruby',
  'bash',
  'sql',
];

// Radix Select has no empty value, so "any" needs one of its own.
const ANY = '__any__';

export type FilterChange = Partial<Record<FilterKey, string | string[]>>;

function TextFilter({
  label,
  hint,
  value,
  onCommit,
}: {
  label: string;
  hint?: string;
  value: string;
  onCommit: (value: string) => void;
}) {
  const id = useId();
  const [draft, setDraft] = useState(value);
  const [committed, setCommitted] = useState(value);
  if (value !== committed) {
    setCommitted(value);
    setDraft(value);
  }
  const commit = () => {
    if (draft.trim() !== value) onCommit(draft.trim());
  };

  return (
    <div>
      <label htmlFor={id} className="mb-2 block font-semibold">
        {label}
      </label>
      <Input
        id={id}
        type="text"
        value={draft}
        placeholder={hint}
        onChange={event => setDraft(event.target.value)}
        onBlur={commit}
        onKeyDown={event => {
          if (event.key === 'Enter') commit();
        }}
      />
    </div>
  );
}

function DateFilter({
  label,
  value,
  onCommit,
}: {
  label: string;
  value: string;
  onCommit: (value: string) => void;
}) {
  const id = useId();
  return (
    <div>
      <label htmlFor={id} className="mb-2 block font-semibold">
        {label}
      </label>
      <Input id={id} type="date" value={value} onChange={event => onCommit(event.target.value)} />
    </div>
  );
}

function PickFilter({
  label,
  options,
  value,
  onCommit,
}: {
  label: string;
  options: { value: string; label: string }[];
  value: string;
  onCommit: (value: string) => void;
}) {
  const id = useId();
  return (
    <div>
      <label htmlFor={id} className="mb-2 block font-semibold">
        {label}
      </label>
      <Select value={value} onValueChange={onCommit}>
        <SelectTrigger id={id}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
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

function Choices({ legend, children }: { legend: string; children: ReactNode }) {
  return (
    <fieldset className="col-span-full min-w-0">
      <legend className="mb-2 font-semibold">{legend}</legend>
      <div className="flex flex-wrap gap-1">{children}</div>
    </fieldset>
  );
}

function Choice({
  pressed,
  onClick,
  fill = 'bg-fill-magenta text-fill-ink',
  children,
}: {
  pressed: boolean;
  onClick: () => void;
  fill?: string;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      onClick={onClick}
      className={`flex min-h-11 items-center gap-2.5 px-4 font-semibold transition-colors duration-100 ${
        pressed ? fill : 'bg-sc-bg-highlight hover:bg-sc-bg-surface'
      }`}
    >
      {children}
    </button>
  );
}

interface SearchFiltersProps {
  id: string;
  mode: SearchMode;
  params: URLSearchParams;
  /** How many there are of each kind of memory. */
  kindCounts: Record<string, number>;
  sources: { id: string; name: string }[];
  onChange: (changes: FilterChange) => void;
}

/** Everything a search can be narrowed by, apart from its words. */
export function SearchFilters({
  id,
  mode,
  params,
  kindCounts,
  sources,
  onChange,
}: SearchFiltersProps) {
  const on = countFilters(params, MODE_FILTERS[mode]);
  const value = (key: FilterKey) => params.get(key) ?? '';
  const text = (key: FilterKey, label: string, hint?: string) => (
    <TextFilter
      label={label}
      {...(hint ? { hint } : {})}
      value={value(key)}
      onCommit={next => onChange({ [key]: next })}
    />
  );

  return (
    <div
      id={id}
      className="grid gap-x-1 gap-y-6 bg-sc-bg-elevated px-5.5 py-6 sm:grid-cols-2 xl:grid-cols-4"
    >
      {(mode === 'all' || mode === 'memory') && (
        <>
          {mode === 'all' && (
            <p className="col-span-full text-lg">
              These narrow raw notes. Memories and docs show up either way.
            </p>
          )}
          {text('people', 'people', 'ada, nova')}
          {text('labels', 'labels', 'email, launch')}
          <DateFilter
            label="happened after"
            value={value('after')}
            onCommit={after => onChange({ after })}
          />
          <DateFilter
            label="happened before"
            value={value('before')}
            onCommit={before => onChange({ before })}
          />
          <PickFilter
            label="who can read it"
            value={value('scope') || 'private'}
            options={SCOPES.map(scope => ({
              value: scope,
              label: scope === 'private' ? 'only you' : readersShort(scope),
            }))}
            onCommit={scope => onChange({ scope: scope === 'private' ? '' : scope })}
          />
          <details className="group col-span-full" open={countFilters(params, ID_FILTERS) > 0}>
            <summary className="flex min-h-11 w-fit cursor-pointer items-center font-semibold underline underline-offset-4">
              look one up by ID
            </summary>
            <div className="mt-3 grid gap-x-1 gap-y-6 sm:grid-cols-3">
              {text('from', 'source ID')}
              {text('thread', 'thread ID')}
              {text('scope_key', 'project or team ID')}
            </div>
          </details>
        </>
      )}

      {mode === 'knowledge' && (
        <KindFilters params={params} kindCounts={kindCounts} onChange={onChange} />
      )}

      {(mode === 'docs' || mode === 'code') && sources.length > 0 && (
        <PickFilter
          label="from"
          value={value('source') || ANY}
          options={[
            { value: ANY, label: 'every source' },
            ...sources.map(source => ({ value: source.id, label: source.name })),
          ]}
          onCommit={source => onChange({ source: source === ANY ? '' : source })}
        />
      )}

      {mode === 'docs' && (
        <Choices legend="show">
          <Choice pressed={!value('whole')} onClick={() => onChange({ whole: '' })}>
            the passage that matches
          </Choice>
          <Choice pressed={!!value('whole')} onClick={() => onChange({ whole: '1' })}>
            the whole page
          </Choice>
        </Choices>
      )}

      {mode === 'code' && (
        <Choices legend="language">
          <Choice pressed={!value('language')} onClick={() => onChange({ language: '' })}>
            any
          </Choice>
          {LANGUAGES.map(language => (
            <Choice
              key={language}
              pressed={value('language') === language}
              onClick={() => onChange({ language })}
            >
              {language}
            </Choice>
          ))}
        </Choices>
      )}

      {on > 0 && (
        <button
          type="button"
          onClick={() =>
            onChange(Object.fromEntries(MODE_FILTERS[mode].map(key => [key, ''])) as FilterChange)
          }
          className="col-span-full min-h-11 w-fit font-semibold underline underline-offset-4"
        >
          clear {on === 1 ? 'the filter' : `the ${on} filters`}
        </button>
      )}
    </div>
  );
}

// For when what is saved could not be counted.
const USUAL_KINDS = [
  'decision',
  'error_pattern',
  'pattern',
  'rule',
  'procedure',
  'task',
  'project',
];

function KindFilters({
  params,
  kindCounts,
  onChange,
}: Pick<SearchFiltersProps, 'params' | 'kindCounts' | 'onChange'>) {
  const picked = params.getAll('types');
  const status = params.get('status') ?? '';
  const since = params.get('since') ?? '';
  const counted = Object.keys(kindCounts)
    .filter(type => type !== 'document' && (kindCounts[type] ?? 0) > 0)
    .sort((a, b) => (kindCounts[b] ?? 0) - (kindCounts[a] ?? 0));
  const kinds = [...new Set([...(counted.length > 0 ? counted : USUAL_KINDS), ...picked])];

  const toggleKind = (type: string) => {
    const types = picked.includes(type) ? picked.filter(kind => kind !== type) : [...picked, type];
    onChange({ types, ...(types.includes('task') ? {} : { status: '' }) });
  };

  return (
    <>
      {kinds.length > 0 && (
        <Choices legend="kind">
          {kinds.map(type => (
            <Choice
              key={type}
              pressed={picked.includes(type)}
              fill={getEntityFill(type)}
              onClick={() => toggleKind(type)}
            >
              {getEntityLabel(type)}
              {(kindCounts[type] ?? 0) > 0 && (
                <span className="font-extrabold font-widest">{kindCounts[type]}</span>
              )}
            </Choice>
          ))}
        </Choices>
      )}
      {picked.includes('task') && (
        <Choices legend="task status">
          {TASK_STATUSES.map(option => (
            <Choice
              key={option}
              pressed={status === option}
              onClick={() => onChange({ status: status === option ? '' : option })}
            >
              {TASK_STATUS_CONFIG[option].label.toLowerCase()}
            </Choice>
          ))}
        </Choices>
      )}
      <Choices legend="saved">
        <Choice pressed={!since} onClick={() => onChange({ since: '' })}>
          any time
        </Choice>
        {[7, 30].map(days => (
          <Choice
            key={days}
            pressed={since === daysAgo(days)}
            onClick={() => onChange({ since: daysAgo(days) })}
          >
            in the last {days} days
          </Choice>
        ))}
        <Input
          type="date"
          aria-label="saved since"
          value={since}
          onChange={event => onChange({ since: event.target.value })}
        />
      </Choices>
    </>
  );
}
