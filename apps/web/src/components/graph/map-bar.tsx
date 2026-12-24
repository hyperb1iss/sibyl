'use client';

import type { ReactNode, Ref } from 'react';
import {
  Filter,
  Maximize2,
  Minus,
  PlaySolid,
  Plus,
  Search,
  Square,
  X,
} from '@/components/ui/icons';
import type { Grouping } from './hive/hive-data';

const BLOCK =
  'flex min-h-12 items-center justify-center gap-2.5 bg-sc-bg-highlight font-semibold transition-colors duration-100 hover:bg-sc-bg-surface';
const GROUPINGS: Grouping[] = ['project', 'kind', 'person', 'week'];

interface MapBarProps {
  grouping: Grouping;
  onGroup: (grouping: Grouping) => void;
  /** Left out for readers who asked for less motion. */
  replay: { running: boolean; onToggle: () => void } | null;
  term: string;
  found: number | null;
  onTerm: (term: string) => void;
  /** Goes to the next thing that matches the search. */
  onNext: () => void;
  onZoom: (factor: number) => void;
  onWhole: () => void;
  isFullscreen: boolean;
  onFullscreen: () => void;
  /** A memory is open beside the map, and takes some of the room. */
  narrow: boolean;
  /** The kinds, where there is no room for them beside the map. */
  kinds: {
    open: boolean;
    picked: number;
    onToggle: () => void;
    id: string;
    button: Ref<HTMLButtonElement>;
  };
}

function IconBlock({
  label,
  onClick,
  children,
}: {
  label: string;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      onClick={onClick}
      className={`${BLOCK} w-12`}
    >
      {children}
    </button>
  );
}

/** The map's controls, along its bottom edge. */
export function MapBar(props: MapBarProps) {
  const { grouping, replay, term, found, narrow, kinds } = props;
  return (
    <div className="flex flex-wrap items-stretch gap-1 lg:gap-x-4">
      <div
        role="group"
        aria-label="Group by"
        className="grid grid-cols-4 gap-1 bg-sc-bg-dark max-lg:w-full"
      >
        {GROUPINGS.map(option => (
          <button
            key={option}
            type="button"
            aria-pressed={option === grouping}
            onClick={() => props.onGroup(option)}
            className={`min-h-12 px-3 font-semibold transition-colors duration-100 sm:px-4.5 ${
              option === grouping
                ? 'bg-fill-magenta text-fill-ink'
                : 'bg-sc-bg-highlight hover:bg-sc-bg-surface'
            }`}
          >
            {option}
          </button>
        ))}
      </div>

      {replay && (
        <button
          type="button"
          onClick={replay.onToggle}
          aria-label={replay.running ? 'Stop the replay' : 'Replay from the first day'}
          className={`${BLOCK} max-lg:w-12 lg:px-4.5`}
        >
          {replay.running ? (
            <Square width={18} height={18} aria-hidden="true" />
          ) : (
            <PlaySolid width={18} height={18} aria-hidden="true" />
          )}
          <span className="max-lg:hidden">{replay.running ? 'stop' : 'replay'}</span>
        </button>
      )}

      <form
        className="relative min-w-0 flex-1 lg:max-w-72"
        onSubmit={event => {
          event.preventDefault();
          props.onNext();
        }}
      >
        <Search
          width={20}
          height={20}
          aria-hidden="true"
          className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 sm:left-4"
        />
        <input
          type="text"
          aria-label="Find on the map"
          placeholder="find"
          value={term}
          onChange={event => props.onTerm(event.target.value)}
          className={`min-h-12 w-full border-b-3 border-transparent bg-sc-bg-highlight pl-10 text-lg focus:border-sc-cyan focus:outline-none sm:pl-12 ${term ? 'pr-12 sm:pr-24' : 'pr-3'}`}
        />
        {term && (
          <span className="absolute inset-y-0 right-0 flex items-center">
            {found !== null && (
              <span aria-hidden="true" className="font-bold max-sm:hidden">
                {found.toLocaleString('en-US')}
              </span>
            )}
            <button
              type="button"
              aria-label="Clear"
              onClick={() => props.onTerm('')}
              className="flex h-full w-12 items-center justify-center hover:bg-sc-bg-surface"
            >
              <X width={18} height={18} />
            </button>
          </span>
        )}
      </form>

      <button
        ref={kinds.button}
        type="button"
        aria-expanded={kinds.open}
        aria-controls={kinds.id}
        onClick={kinds.onToggle}
        className={`${BLOCK} px-4 lg:hidden`}
      >
        <Filter width={18} height={18} aria-hidden="true" />
        <span className={kinds.picked > 0 ? 'max-sm:sr-only' : ''}>kinds</span>
        {kinds.picked > 0 && (
          <span className="min-w-7 bg-fill-magenta px-2 text-center font-extrabold text-fill-ink">
            <span className="sr-only">, picked: </span>
            {kinds.picked}
          </span>
        )}
      </button>
      <div
        role="group"
        aria-label="View"
        className={`ml-auto flex gap-1 bg-sc-bg-dark max-md:hidden ${narrow ? 'max-2xl:hidden' : ''}`}
      >
        <IconBlock label="Zoom out" onClick={() => props.onZoom(1 / 1.8)}>
          <Minus width={20} height={20} strokeWidth={2.2} />
        </IconBlock>
        <IconBlock label="Zoom in" onClick={() => props.onZoom(1.8)}>
          <Plus width={20} height={20} strokeWidth={2.2} />
        </IconBlock>
        <button type="button" onClick={props.onWhole} className={`${BLOCK} px-4.5`}>
          whole map
        </button>
        <IconBlock
          label={props.isFullscreen ? 'Leave full screen' : 'Full screen'}
          onClick={props.onFullscreen}
        >
          <Maximize2 width={18} height={18} strokeWidth={2.2} />
        </IconBlock>
      </div>
    </div>
  );
}
