'use client';

import { usePathname } from 'next/navigation';
import type { ReactNode } from 'react';
import { useLayoutEffect, useRef } from 'react';
import { CaptureMemoryDialog } from '@/components/dashboard';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
import { tabsFor } from '@/lib/constants/navigation';
import { useProjectContext } from '@/lib/project-context';
import { Breadcrumb } from './breadcrumb';
import { BreadcrumbProvider } from './breadcrumb-context';
import { CaptureMemoryProvider, useCaptureMemory } from './capture-memory-context';
import { CommandPaletteProvider } from './command-palette-context';
import { GlobalCommandPalette } from './global-command-palette';
import { Header } from './header';
import { SectionTabs } from './section-tabs';
import { Sidebar } from './sidebar';

function MainShellContent({ children }: { children: ReactNode }) {
  const { isOpen, captureSurface, closeCaptureMemory } = useCaptureMemory();
  // Until a project scope exists, pages would read every project the viewer
  // can see. Hold the page instead; the default resolves after one fetch.
  const { scopeReady, scopeError } = useProjectContext();
  const pageReady = scopeReady !== false;
  // The trail is for pages that nothing else places: a top-level page names
  // itself, a tabbed one shows its siblings, and settings has its own list.
  const pathname = usePathname();
  const scrollRef = useRef<HTMLDivElement>(null);
  const shownPath = useRef(pathname);
  // Next leaves the scroll alone while a new page's top is on screen, and
  // behind the header counts as on screen. A page opens at its top, unless
  // the link points further down it.
  useLayoutEffect(() => {
    if (shownPath.current === pathname) return;
    shownPath.current = pathname;
    if (!window.location.hash) scrollRef.current?.scrollTo?.({ top: 0 });
  }, [pathname]);
  const segments = pathname.split('/').filter(Boolean);
  const isDetailPage = segments.length > 1 && segments[0] !== 'settings' && !tabsFor(pathname);

  return (
    <div className="flex h-dvh overflow-hidden">
      <Sidebar />
      <div
        ref={scrollRef}
        className="min-w-0 flex-1 scroll-pt-header overflow-y-auto overflow-x-hidden bg-sc-bg-dark px-[clamp(16px,3.4vw,48px)] pb-14"
        style={{ scrollbarGutter: 'stable' }}
      >
        <Header />
        <main className="pt-4 md:pt-6">
          {isDetailPage && <Breadcrumb className="-mt-2 mb-4" />}
          <SectionTabs />
          {pageReady ? (
            children
          ) : scopeError ? (
            <ErrorState
              title="your projects didn't load."
              message="Try again, or choose all projects at the top."
              action={<Button onClick={() => window.location.reload()}>try again</Button>}
            />
          ) : (
            <output
              className="block min-h-[40vh] animate-pulse bg-sc-bg-elevated"
              aria-busy="true"
              aria-label="Choosing a project"
            />
          )}
        </main>
      </div>

      <CaptureMemoryDialog
        isOpen={isOpen}
        onClose={closeCaptureMemory}
        captureSurface={captureSurface}
      />
      <GlobalCommandPalette />
    </div>
  );
}

export function MainShell({ children }: { children: ReactNode }) {
  return (
    <BreadcrumbProvider>
      <CaptureMemoryProvider>
        <CommandPaletteProvider>
          <MainShellContent>{children}</MainShellContent>
        </CommandPaletteProvider>
      </CaptureMemoryProvider>
    </BreadcrumbProvider>
  );
}
