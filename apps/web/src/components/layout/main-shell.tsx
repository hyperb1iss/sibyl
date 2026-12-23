'use client';

import { usePathname } from 'next/navigation';
import type { ReactNode } from 'react';
import { CaptureMemoryDialog } from '@/components/dashboard';
import { AsyncBoundary } from '@/components/error-boundary';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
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
  // A top-level page names itself; the trail earns its place one level down.
  const isDetailPage = usePathname().split('/').filter(Boolean).length > 1;

  return (
    <div className="flex h-dvh overflow-hidden">
      <Sidebar />
      <div
        className="min-w-0 flex-1 overflow-y-auto overflow-x-hidden bg-sc-bg-dark px-[clamp(16px,3.4vw,48px)] pb-14"
        style={{ scrollbarGutter: 'stable' }}
      >
        <Header />
        <main className="pt-4 md:pt-6">
          {isDetailPage && <Breadcrumb className="mb-6" />}
          <SectionTabs />
          {pageReady ? (
            <AsyncBoundary level="page">{children}</AsyncBoundary>
          ) : scopeError ? (
            <ErrorState
              title="Projects unavailable"
              message="Reload to choose a project, or select All Projects explicitly."
              action={<Button onClick={() => window.location.reload()}>Reload</Button>}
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
