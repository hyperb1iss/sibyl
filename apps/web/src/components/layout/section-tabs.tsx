'use client';

import Link from 'next/link';
import { usePathname, useSearchParams } from 'next/navigation';
import { tabsFor, withProjectsContext } from '@/lib/constants/navigation';

/** The sibling pages of the area you are in. Renders nothing elsewhere. */
export function SectionTabs() {
  const pathname = usePathname();
  const projects = useSearchParams().get('projects');
  const tabs = tabsFor(pathname);
  if (!tabs) return null;

  return (
    <nav aria-label="In this section" className="mb-6 flex gap-x-6 overflow-x-auto sm:gap-x-7">
      {tabs.map(tab => {
        const active = tab.href === pathname;
        return (
          <Link
            key={tab.href}
            href={withProjectsContext(tab.href, projects)}
            aria-current={active ? 'page' : undefined}
            className={`flex min-h-11 items-center border-b-4 text-lg font-semibold font-wide lowercase transition-colors duration-100 ${
              active
                ? 'border-fill-magenta text-sc-fg-primary'
                : 'border-transparent text-sc-fg-muted hover:text-sc-fg-primary'
            }`}
          >
            {tab.label}
          </Link>
        );
      })}
    </nav>
  );
}
