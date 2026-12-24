'use client';

import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { Menu, Plus, Search } from '@/components/ui/icons';
import { withProjectsContext } from '@/lib/constants/navigation';
import { useCommandPalette } from './command-palette-context';
import { useMobileNav } from './mobile-nav-context';
import { ProjectSelector } from './project-selector';

const BLOCK =
  'flex h-13 shrink-0 items-center transition-colors duration-100 bg-sc-bg-elevated text-sc-fg-primary hover:bg-sc-bg-surface';

/** One row of flush blocks: ask, pick a project, add a task. */
export function Header() {
  const { toggle } = useMobileNav();
  const { open: openCommandPalette } = useCommandPalette();
  const projects = useSearchParams().get('projects');

  return (
    <header className="sticky top-0 z-40 flex gap-1 bg-sc-bg-dark pt-4 pb-4 md:pt-6">
      <button
        type="button"
        onClick={toggle}
        className={`${BLOCK} w-13 justify-center md:hidden`}
        aria-label="Open navigation menu"
      >
        <Menu width={24} height={24} />
      </button>

      {/* Looks like a field, opens the omnibox */}
      <button
        type="button"
        onClick={openCommandPalette}
        aria-label="Search knowledge"
        aria-haspopup="dialog"
        aria-keyshortcuts="Meta+K Control+K"
        className={`${BLOCK} w-13 justify-center sm:w-auto sm:min-w-0 sm:flex-1 sm:justify-start sm:gap-3.5 sm:px-4.5`}
      >
        <Search width={22} height={22} aria-hidden="true" className="shrink-0" />
        <span className="hidden flex-1 truncate text-left text-lg text-sc-fg-muted sm:block">
          ask your memory anything
        </span>
        <kbd className="hidden font-mono text-sm text-sc-fg-muted md:block">⌘K</kbd>
      </button>

      <ProjectSelector />

      <Link
        href={withProjectsContext('/tasks?new=1', projects)}
        aria-label="New task"
        className="flex h-13 w-13 shrink-0 items-center justify-center bg-fill-magenta font-bold font-wide text-fill-ink transition-colors duration-100 hover:bg-fill-magenta-bright sm:w-auto sm:gap-2 sm:pr-5.5 sm:pl-4"
      >
        <Plus width={24} height={24} strokeWidth={2.2} aria-hidden="true" />
        <span className="hidden sm:inline">new task</span>
      </Link>
    </header>
  );
}
