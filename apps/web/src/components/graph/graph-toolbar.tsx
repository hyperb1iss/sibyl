'use client';

import { type ReactNode, useEffect, useId, useRef, useState } from 'react';
import { Search, X } from '@/components/ui/icons';
import { KindHex } from '@/components/ui/kind-hex';
import { getEntityFill, getEntityLabel } from '@/lib/constants/entities';
import type { ZoomLevelName } from './semantic-zoom';

const BLOCK =
  'flex min-h-12 shrink-0 items-center justify-center bg-sc-bg-highlight font-semibold transition-colors duration-100 hover:bg-sc-bg-surface';
const ROW =
  'flex min-h-11 w-full items-center gap-3 px-3.5 text-left font-semibold -outline-offset-3 transition-colors duration-100';

export interface GraphAreaOption {
  id: string;
  label: string;
  memberCount: number;
}

export interface GraphKindOption {
  type: string;
  count: number;
}

interface GraphToolbarProps {
  zoomLevel: ZoomLevelName;
  onJumpToLevel: (level: 'domains' | 'entities') => void;
  onZoomIn: () => void;
  onZoomOut: () => void;
  isFullscreen: boolean;
  onToggleFullscreen: () => void;
  searchTerm: string;
  onSearchChange: (term: string) => void;
  /** Goes to the next thing that matches the search. */
  onSearchSubmit: () => void;
  areas: GraphAreaOption[];
  /** The kinds are on screen next to the map already, where there is room for them. */
  kindsBeside: boolean;
  selectedArea: string | null;
  onSelectArea: (id: string | null) => void;
  kinds: GraphKindOption[];
  selectedTypes: string[];
  onTypesChange: (types: string[]) => void;
  includeShared: boolean;
  onIncludeSharedChange: (next: boolean) => void;
  sharedLabel: string;
  sharedAvailable: boolean;
  focusProjects: boolean;
  onFocusProjectsChange: (next: boolean) => void;
  focusedProjectCount: number;
  focusAvailable: boolean;
}

function MenuToggle({
  pressed,
  onClick,
  children,
}: {
  pressed: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      onClick={onClick}
      className={`min-h-11 px-4 font-semibold -outline-offset-3 transition-colors duration-100 ${
        pressed ? 'bg-fill-magenta text-fill-ink' : 'bg-sc-bg-highlight hover:bg-sc-bg-elevated'
      }`}
    >
      {children}
    </button>
  );
}

/** What each color stands for. Picking one leaves only that kind on the map. */
export function KindFilter({
  kinds,
  selectedTypes,
  onTypesChange,
  className = '',
}: {
  kinds: GraphKindOption[];
  selectedTypes: string[];
  onTypesChange: (types: string[]) => void;
  className?: string;
}) {
  const toggle = (type: string) =>
    onTypesChange(
      selectedTypes.includes(type)
        ? selectedTypes.filter(selected => selected !== type)
        : [...selectedTypes, type]
    );

  return (
    <div className={`flex flex-col gap-0.5 overflow-y-auto ${className}`}>
      {kinds.map(({ type, count }) => {
        const selected = selectedTypes.includes(type);
        return (
          <button
            key={type}
            type="button"
            aria-pressed={selected}
            onClick={() => toggle(type)}
            className={`${ROW} shrink-0 ${
              selected ? getEntityFill(type) : 'bg-sc-bg-highlight hover:bg-sc-bg-elevated'
            }`}
          >
            <KindHex type={type} size="xs" onFill={selected} labelled={false} />
            <span className="min-w-0 flex-1 truncate">{getEntityLabel(type)}</span>
            <span className="font-extrabold font-widest">{count.toLocaleString()}</span>
          </button>
        );
      })}
      {selectedTypes.length > 0 && (
        <button
          type="button"
          onClick={() => onTypesChange([])}
          className={`${ROW} shrink-0 underline underline-offset-4`}
        >
          show everything
        </button>
      )}
    </div>
  );
}

/** The map's controls along its bottom edge: find, zoom, go back out, and one menu. */
export function GraphToolbar(props: GraphToolbarProps) {
  const { searchTerm, onSearchChange, selectedTypes, focusProjects, focusAvailable } = props;
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuId = useId();
  const onlyPicked = focusAvailable && focusProjects ? 1 : 0;
  const filters = selectedTypes.length + onlyPicked;

  useEffect(() => {
    if (!menuOpen) return;
    const closeOutside = (event: PointerEvent) => {
      const target = event.target as Node;
      if (menuRef.current?.contains(target) || triggerRef.current?.contains(target)) return;
      setMenuOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      setMenuOpen(false);
      triggerRef.current?.focus();
    };
    document.addEventListener('pointerdown', closeOutside);
    document.addEventListener('keydown', closeOnEscape, true);
    return () => {
      document.removeEventListener('pointerdown', closeOutside);
      document.removeEventListener('keydown', closeOnEscape, true);
    };
  }, [menuOpen]);

  return (
    <div className="relative z-10 shrink-0">
      {menuOpen && (
        <div
          ref={menuRef}
          id={menuId}
          className="absolute bottom-full left-0 mb-1 max-h-[calc(100dvh-14rem)] w-full overflow-y-auto bg-sc-bg-surface p-4 sm:max-w-2xl"
        >
          <GraphMenu {...props} onDone={() => setMenuOpen(false)} />
        </div>
      )}
      <div className="flex w-full gap-1 sm:max-w-2xl">
        <form
          className="relative min-w-0 flex-1"
          onSubmit={event => {
            event.preventDefault();
            props.onSearchSubmit();
          }}
        >
          <Search
            width={20}
            height={20}
            aria-hidden="true"
            className="pointer-events-none absolute top-1/2 left-4 -translate-y-1/2"
          />
          <input
            type="text"
            aria-label="Find on the map"
            placeholder="find"
            value={searchTerm}
            onChange={event => onSearchChange(event.target.value)}
            className="min-h-12 w-full border-b-3 border-transparent bg-sc-bg-highlight pr-12 pl-12 text-lg focus:border-sc-cyan focus:outline-none"
          />
          {searchTerm && (
            <button
              type="button"
              aria-label="Clear"
              onClick={() => onSearchChange('')}
              className="absolute inset-y-0 right-0 flex w-12 items-center justify-center hover:bg-sc-bg-surface"
            >
              <X width={18} height={18} />
            </button>
          )}
        </form>
        <button
          type="button"
          aria-label="Zoom out"
          onClick={props.onZoomOut}
          className={`${BLOCK} w-12 max-sm:hidden`}
        >
          <span aria-hidden="true" className="text-2xl font-bold">
            −
          </span>
        </button>
        <button
          type="button"
          aria-label="Zoom in"
          onClick={props.onZoomIn}
          className={`${BLOCK} w-12 max-sm:hidden`}
        >
          <span aria-hidden="true" className="text-2xl font-bold">
            +
          </span>
        </button>
        <button
          type="button"
          onClick={() => props.onJumpToLevel('domains')}
          className={`${BLOCK} px-4.5`}
        >
          whole map
        </button>
        <button
          ref={triggerRef}
          type="button"
          aria-expanded={menuOpen}
          aria-controls={menuOpen ? menuId : undefined}
          onClick={() => setMenuOpen(open => !open)}
          className={`${BLOCK} px-4.5 ${menuOpen ? 'bg-sc-bg-surface' : ''}`}
        >
          more
          {filters > 0 && (
            <span
              className={`-mr-1.5 ml-3 min-w-7 bg-fill-magenta px-2 text-center font-extrabold text-fill-ink ${
                props.kindsBeside && onlyPicked === 0 ? 'lg:hidden' : ''
              }`}
            >
              <span className="sr-only">filters on: </span>
              {filters}
            </span>
          )}
        </button>
      </div>
    </div>
  );
}

function GraphMenu({
  zoomLevel,
  onJumpToLevel,
  isFullscreen,
  onToggleFullscreen,
  areas,
  selectedArea,
  onSelectArea,
  kinds,
  kindsBeside,
  selectedTypes,
  onTypesChange,
  includeShared,
  onIncludeSharedChange,
  sharedLabel,
  sharedAvailable,
  focusProjects,
  onFocusProjectsChange,
  focusedProjectCount,
  focusAvailable,
  onDone,
}: GraphToolbarProps & { onDone: () => void }) {
  return (
    <div
      className={`grid grid-cols-1 gap-6 ${kindsBeside ? 'sm:max-lg:grid-cols-2' : 'sm:grid-cols-2'}`}
    >
      {kinds.length > 0 && (
        <section aria-label="Kinds" className={kindsBeside ? 'lg:hidden' : ''}>
          <h2 className="mb-2 text-xl">show only</h2>
          <KindFilter
            kinds={kinds}
            selectedTypes={selectedTypes}
            onTypesChange={onTypesChange}
            className="sm:max-h-80"
          />
        </section>
      )}

      {areas.length > 0 && (
        <section aria-label="Areas">
          <h2 className="mb-2 text-xl">go to</h2>
          <div className="flex flex-col gap-0.5 sm:max-h-80 overflow-y-auto">
            {areas.map(area => {
              const selected = area.id === selectedArea;
              return (
                <button
                  key={area.id}
                  type="button"
                  aria-pressed={selected}
                  onClick={() => {
                    onSelectArea(selected ? null : area.id);
                    if (!selected) onDone();
                  }}
                  className={`${ROW} shrink-0 ${
                    selected
                      ? 'bg-fill-magenta text-fill-ink'
                      : 'bg-sc-bg-highlight hover:bg-sc-bg-elevated'
                  }`}
                >
                  <span className="min-w-0 flex-1 truncate">{area.label}</span>
                  <span className="font-extrabold font-widest">
                    {area.memberCount.toLocaleString()}
                  </span>
                </button>
              );
            })}
          </div>
        </section>
      )}

      <div className="col-span-full flex flex-wrap gap-1">
        {areas.length > 0 && (
          <MenuToggle
            pressed={zoomLevel === 'entities'}
            onClick={() => onJumpToLevel(zoomLevel === 'entities' ? 'domains' : 'entities')}
          >
            open every area
          </MenuToggle>
        )}
        {focusAvailable && (
          <MenuToggle pressed={focusProjects} onClick={() => onFocusProjectsChange(!focusProjects)}>
            {focusedProjectCount === 1
              ? 'only the picked project'
              : `only the ${focusedProjectCount} picked projects`}
          </MenuToggle>
        )}
        {focusProjects && sharedAvailable && (
          <MenuToggle pressed={includeShared} onClick={() => onIncludeSharedChange(!includeShared)}>
            with {sharedLabel}
          </MenuToggle>
        )}
        <MenuToggle pressed={isFullscreen} onClick={onToggleFullscreen}>
          full screen
        </MenuToggle>
      </div>
    </div>
  );
}
