'use client';

import * as DialogPrimitive from '@radix-ui/react-dialog';
import { useRouter, useSearchParams } from 'next/navigation';
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { DialogOverlay } from '@/components/ui/dialog';
import { type IconComponent, Plus, Search, X } from '@/components/ui/icons';
import { KindHex } from '@/components/ui/kind-hex';
import { Spinner } from '@/components/ui/spinner';
import { THEME_OPTIONS } from '@/components/ui/theme-options';
import type { SearchResult } from '@/lib/api/search';
import { NAVIGATION, withProjectsContext } from '@/lib/constants/navigation';
import { useSearch } from '@/lib/hooks/search';
import { useDebouncedValue } from '@/lib/hooks/shared';
import { isEditableTarget } from '@/lib/keyboard';
import { getSearchResultHref } from '@/lib/search-links';
import { type Theme, useTheme } from '@/lib/theme';

/**
 * The Cmd+K omnibox: commands, navigation, and live search in one list.
 *
 * Commands and navigation filter locally; once the query settles (150ms) the
 * unified search API fills Work / Memory / Docs groups. A final row always
 * hands off to the full /search page for the same query.
 */

type PaletteGroupId = 'commands' | 'navigation' | 'work' | 'memory' | 'docs' | 'search';

interface PaletteItem {
  id: string;
  group: PaletteGroupId;
  label: string;
  description?: string;
  /** What a live result is. */
  kind?: string;
  /** What a command or a page looks like elsewhere in the app. */
  icon?: IconComponent;
  /** Extra lowercase text that should match the query. */
  keywords?: string;
  run: () => void;
}

interface PaletteGroup {
  id: PaletteGroupId;
  label: string;
  items: PaletteItem[];
}

const GROUP_ORDER: PaletteGroupId[] = [
  'commands',
  'navigation',
  'work',
  'memory',
  'docs',
  'search',
];
const GROUP_LABELS: Record<PaletteGroupId, string> = {
  commands: 'commands',
  navigation: 'pages',
  work: 'work',
  memory: 'memory',
  docs: 'docs',
  search: 'search',
};

const LIVE_SEARCH_DEBOUNCE_MS = 150;
const LIVE_QUERY_MIN_CHARS = 2;
const LIVE_FETCH_LIMIT = 24;
const LIVE_RESULTS_PER_GROUP = 8;
const WORK_TYPES = new Set(['task', 'epic', 'project', 'milestone']);

function liveGroupFor(result: SearchResult): Extract<PaletteGroupId, 'work' | 'memory' | 'docs'> {
  if (result.result_origin === 'document') return 'docs';
  if (WORK_TYPES.has(result.type)) return 'work';
  return 'memory';
}

function cleanSnippet(content: string | null | undefined): string | undefined {
  if (!content) return undefined;
  const text = content
    .replace(/<\/?mark>/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  return text || undefined;
}

function matchesQuery(item: PaletteItem, needle: string): boolean {
  if (!needle) return true;
  const haystack = `${item.label} ${item.description ?? ''} ${item.keywords ?? ''}`.toLowerCase();
  return haystack.includes(needle);
}

interface CommandPaletteProps {
  isOpen: boolean;
  onClose: () => void;
  /** Override for "New task"; defaults to routing to /tasks?new=1. */
  onCreateTask?: () => void;
}

export function CommandPalette({ isOpen, onClose, onCreateTask }: CommandPaletteProps) {
  // Whatever had focus when the palette opened. Radix restores focus to a
  // Dialog.Trigger on close and this palette has none (it opens from a chord
  // or the header button), so the restore is done here instead.
  const openerRef = useRef<HTMLElement | null>(null);

  return (
    <DialogPrimitive.Root
      open={isOpen}
      onOpenChange={open => {
        if (!open) onClose();
      }}
    >
      <DialogPrimitive.Portal>
        <DialogOverlay />
        <DialogPrimitive.Content
          aria-describedby={undefined}
          onOpenAutoFocus={() => {
            const active = document.activeElement;
            openerRef.current = active instanceof HTMLElement ? active : null;
          }}
          onCloseAutoFocus={event => {
            event.preventDefault();
            const opener = openerRef.current;
            openerRef.current = null;
            if (opener && document.contains(opener)) {
              opener.focus();
            }
          }}
          className="fixed top-4 left-1/2 z-50 flex max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] max-w-3xl -translate-x-1/2 flex-col bg-sc-bg-dark focus:outline-none sm:top-[10vh] sm:max-h-[80vh]"
        >
          <DialogPrimitive.Title className="sr-only">Command palette</DialogPrimitive.Title>
          <PaletteBody onClose={onClose} onCreateTask={onCreateTask} />
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

// Mounted only while the dialog is open, so query and selection reset for free.
function PaletteBody({ onClose, onCreateTask }: Omit<CommandPaletteProps, 'isOpen'>) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { theme, setPreference } = useTheme();
  const listId = useId();
  const listRef = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState('');
  const [selectedIndex, setSelectedIndex] = useState(0);

  const trimmedQuery = query.trim();
  const needle = trimmedQuery.toLowerCase();
  const debouncedQuery = useDebouncedValue(trimmedQuery, LIVE_SEARCH_DEBOUNCE_MS);
  const liveEnabled = debouncedQuery.length >= LIVE_QUERY_MIN_CHARS;
  const projects = searchParams.get('projects');

  const {
    data: liveData,
    isFetching: liveFetching,
    isError: liveFailed,
  } = useSearch(
    {
      query: debouncedQuery,
      limit: LIVE_FETCH_LIMIT,
      include_documents: true,
      include_graph: true,
      include_raw_memory: true,
    },
    { enabled: liveEnabled, keepPreviousResults: false }
  );

  const navigate = useCallback(
    (href: string) => {
      onClose();
      router.push(href);
    },
    [onClose, router]
  );

  const groups = useMemo<PaletteGroup[]>(() => {
    // Flip between the two visible themes. The header toggle cycles through
    // System, which from here reads as a no-op whenever System already
    // resolves to the theme on screen.
    const nextTheme: Theme = theme === 'dawn' ? 'neon' : 'dawn';
    const nextThemeLabel =
      THEME_OPTIONS.find(option => option.value === nextTheme)?.label ?? nextTheme;

    const commands: PaletteItem[] = [
      {
        id: 'cmd-new-task',
        group: 'commands',
        label: 'new task',
        icon: Plus,
        keywords: 'create add todo board',
        run: () => {
          if (onCreateTask) {
            onClose();
            onCreateTask();
            return;
          }
          navigate(withProjectsContext('/tasks?new=1', projects));
        },
      },
      {
        id: 'cmd-toggle-theme',
        group: 'commands',
        label: 'toggle theme',
        icon: THEME_OPTIONS.find(option => option.value === nextTheme)?.icon,
        description: `Switch to ${nextThemeLabel}`,
        keywords: 'dark light neon dawn appearance',
        run: () => {
          onClose();
          setPreference(nextTheme);
        },
      },
    ];

    const navigation: PaletteItem[] = NAVIGATION.map(item => ({
      id: `nav-${item.href}`,
      group: 'navigation',
      label: `go to ${item.name.toLowerCase()}`,
      icon: item.icon,
      // The names these pages have in the address, and had in older versions.
      keywords: item.href === '/' ? 'dashboard' : item.href,
      run: () => navigate(withProjectsContext(item.href, projects)),
    }));

    const live: PaletteItem[] = [];
    if (liveEnabled && liveData) {
      const seen: Partial<Record<PaletteGroupId, number>> = {};
      for (const result of liveData.results) {
        const group = liveGroupFor(result);
        const count = (seen[group] ?? 0) + 1;
        seen[group] = count;
        if (count > LIVE_RESULTS_PER_GROUP) continue;
        const snippet = cleanSnippet(result.content);
        live.push({
          id: `live-${result.id}`,
          group,
          label: result.name,
          // Many work items carry their title as content; skip the echo.
          description: snippet === result.name ? undefined : snippet,
          kind: group === 'docs' ? 'document' : result.type,
          run: () => navigate(getSearchResultHref(result)),
        });
      }
    }

    const searchHref = trimmedQuery ? `/search?q=${encodeURIComponent(trimmedQuery)}` : '/search';
    const searchRow: PaletteItem = {
      id: 'search-everything',
      group: 'search',
      label: trimmedQuery ? `search everything for "${trimmedQuery}"` : 'open search',
      icon: Search,
      run: () => navigate(withProjectsContext(searchHref, projects)),
    };

    const items = [
      ...[...commands, ...navigation].filter(item => matchesQuery(item, needle)),
      ...live,
      searchRow,
    ];

    return GROUP_ORDER.map(id => ({
      id,
      label: GROUP_LABELS[id],
      items: items.filter(item => item.group === id),
    })).filter(group => group.items.length > 0);
  }, [
    liveData,
    liveEnabled,
    navigate,
    needle,
    onClose,
    onCreateTask,
    projects,
    setPreference,
    theme,
    trimmedQuery,
  ]);

  const flatItems = useMemo(() => groups.flatMap(group => group.items), [groups]);
  const indexById = useMemo(
    () => new Map(flatItems.map((item, index) => [item.id, index])),
    [flatItems]
  );
  const activeIndex = Math.min(selectedIndex, Math.max(flatItems.length - 1, 0));
  const activeItem = flatItems[activeIndex];
  const optionId = (item: PaletteItem) => `${listId}-option-${item.id}`;
  const liveCount = groups
    .filter(group => group.id === 'work' || group.id === 'memory' || group.id === 'docs')
    .reduce((total, group) => total + group.items.length, 0);

  // Keep the highlighted row visible while arrowing through a long list.
  useEffect(() => {
    const row = listRef.current?.querySelector<HTMLElement>(`[data-index="${activeIndex}"]`);
    row?.scrollIntoView({ block: 'nearest' });
  }, [activeIndex]);

  const handleKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    switch (event.key) {
      case 'ArrowDown':
        event.preventDefault();
        setSelectedIndex(Math.min(activeIndex + 1, flatItems.length - 1));
        break;
      case 'ArrowUp':
        event.preventDefault();
        setSelectedIndex(Math.max(activeIndex - 1, 0));
        break;
      case 'Home':
        event.preventDefault();
        setSelectedIndex(0);
        break;
      case 'End':
        event.preventDefault();
        setSelectedIndex(Math.max(flatItems.length - 1, 0));
        break;
      case 'Enter':
        event.preventDefault();
        activeItem?.run();
        break;
      default:
        break;
    }
  };

  return (
    <>
      <div className="relative shrink-0">
        <Search
          width={26}
          height={26}
          aria-hidden="true"
          className="pointer-events-none absolute top-1/2 left-5 -translate-y-1/2 max-sm:hidden"
        />
        <input
          type="text"
          role="combobox"
          value={query}
          onChange={event => {
            setQuery(event.target.value);
            setSelectedIndex(0);
          }}
          onKeyDown={handleKeyDown}
          aria-expanded="true"
          aria-controls={listId}
          aria-activedescendant={activeItem ? optionId(activeItem) : undefined}
          aria-autocomplete="list"
          aria-label="Search or run a command"
          placeholder="ask your memory anything"
          autoComplete="off"
          spellCheck={false}
          className="min-h-17 w-full border-b-3 border-sc-cyan bg-sc-bg-highlight pr-24 pl-5 text-xl text-sc-fg-primary placeholder:text-sc-fg-muted focus:outline-none sm:pl-15 sm:text-2xl"
        />
        <div className="absolute inset-y-0 right-0 flex items-center">
          {liveFetching && <Spinner size="sm" />}
          <DialogPrimitive.Close
            aria-label="Close"
            className="flex h-full w-14 items-center justify-center -outline-offset-3 hover:bg-sc-bg-surface"
          >
            <X width={22} height={22} />
          </DialogPrimitive.Close>
        </div>
      </div>

      <div
        ref={listRef}
        id={listId}
        role="listbox"
        aria-label="Palette results"
        className="flex min-h-0 flex-col gap-3 overflow-y-auto pt-1"
      >
        {groups.map(group => (
          <div
            key={group.id}
            role="group"
            aria-label={group.label}
            className="flex flex-col gap-0.5"
          >
            {group.items.map(item => {
              const index = indexById.get(item.id) ?? 0;
              return (
                <PaletteRow
                  key={item.id}
                  item={item}
                  index={index}
                  optionId={optionId(item)}
                  selected={index === activeIndex}
                  onHover={setSelectedIndex}
                />
              );
            })}
          </div>
        ))}
      </div>
      {liveEnabled && liveCount === 0 && (
        <p
          role="status"
          className="shrink-0 bg-sc-bg-elevated px-5 py-3.5 text-lg text-sc-fg-muted"
        >
          {liveFetching
            ? 'Looking through everything saved.'
            : liveFailed
              ? "Search isn't working right now."
              : `Nothing saved about "${debouncedQuery}" yet.`}
        </p>
      )}
    </>
  );
}

interface PaletteRowProps {
  item: PaletteItem;
  index: number;
  optionId: string;
  selected: boolean;
  onHover: (index: number) => void;
}

function PaletteRow({ item, index, optionId, selected, onHover }: PaletteRowProps) {
  return (
    <div
      id={optionId}
      role="option"
      aria-selected={selected}
      tabIndex={-1}
      data-index={index}
      onClick={item.run}
      onMouseMove={() => onHover(index)}
      className={`flex min-h-12 shrink-0 cursor-pointer ${
        selected ? 'bg-fill-magenta text-fill-ink' : 'bg-sc-bg-elevated text-sc-fg-primary'
      }`}
    >
      <span className="flex w-14 shrink-0 items-center justify-end">
        {item.kind ? (
          <KindHex type={item.kind} size="sm" onFill={selected} />
        ) : (
          item.icon && (
            <span className="flex w-8 justify-center">
              <item.icon width={20} height={20} strokeWidth={2} aria-hidden="true" />
            </span>
          )
        )}
      </span>
      <span
        className={`flex min-w-0 flex-1 flex-wrap items-center gap-x-4 pr-5 pl-4 ${item.kind ? 'py-2.5' : 'py-1.5'}`}
      >
        <span className="max-w-full text-lg leading-snug font-semibold font-wide max-sm:line-clamp-2 sm:truncate">
          {item.label}
        </span>
        {item.description && (
          <span
            className={`truncate ${item.kind ? 'w-full max-sm:hidden' : ''} ${selected ? '' : 'text-sc-fg-muted'}`}
          >
            {item.description}
          </span>
        )}
      </span>
    </div>
  );
}

/**
 * Page-level single-key shortcuts. Cmd+K belongs to CommandPaletteProvider;
 * this only binds "c" for quick task creation outside text fields.
 */
export function useKeyboardShortcuts(options: { onCreateTask?: () => void }) {
  const { onCreateTask } = options;

  useEffect(() => {
    if (!onCreateTask) return;

    const handleKeyDown = (event: KeyboardEvent) => {
      if (isEditableTarget(event.target)) return;
      if (event.key === 'c' && !event.metaKey && !event.ctrlKey && !event.altKey) {
        event.preventDefault();
        onCreateTask();
      }
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [onCreateTask]);
}
