import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@/test/utils';
import { MainShell } from './main-shell';
import { MobileNavProvider } from './mobile-nav-context';

const hooks = vi.hoisted(() => ({
  useCreateEntity: vi.fn(),
  useMe: vi.fn(),
  useOrgs: vi.fn(),
  useProjects: vi.fn(),
  useProjectContext: vi.fn(),
  useSwitchOrg: vi.fn(),
}));

const navigation = vi.hoisted(() => ({ pathname: '/' }));

vi.mock('next/navigation', () => ({
  usePathname: () => navigation.pathname,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock('@/lib/hooks/auth', () => ({
  useMe: hooks.useMe,
  useOrgs: hooks.useOrgs,
  useSwitchOrg: hooks.useSwitchOrg,
}));
vi.mock('@/lib/hooks/graph', () => ({ useCreateEntity: hooks.useCreateEntity }));
vi.mock('@/lib/hooks/work-items', () => ({ useProjects: hooks.useProjects }));
vi.mock('@/lib/project-context', () => ({
  useProjectContext: hooks.useProjectContext,
  useProjectFilter: () => undefined,
}));
vi.mock('@/components/onboarding', () => ({
  OnboardingGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock('./sidebar', () => ({
  Sidebar: () => <div data-testid="sidebar" />,
}));

describe('MainShell', () => {
  beforeEach(() => {
    navigation.pathname = '/';
    hooks.useCreateEntity.mockReturnValue({
      mutateAsync: vi.fn().mockResolvedValue({ id: 'entity_123' }),
      isPending: false,
    });
    hooks.useMe.mockReturnValue({ data: null });
    hooks.useOrgs.mockReturnValue({ data: { orgs: [] } });
    hooks.useProjects.mockReturnValue({ data: { entities: [] } });
    hooks.useProjectContext.mockReturnValue({
      selectedProjects: [],
      isAll: true,
      toggleProject: vi.fn(),
      setProjects: vi.fn(),
      selectProject: vi.fn(),
      clearProjects: vi.fn(),
      contextEnabled: false,
      scopeReady: true,
    });
    hooks.useSwitchOrg.mockReturnValue({
      mutateAsync: vi.fn(),
      isPending: false,
    });
  });

  it('keeps capture launchers out of the shell chrome', () => {
    render(
      <MobileNavProvider>
        <MainShell>
          <div>Shell content</div>
        </MainShell>
      </MobileNavProvider>
    );

    expect(screen.queryByRole('button', { name: /capture memory/i })).not.toBeInTheDocument();
  });

  it.each([
    ['/tasks', false, false],
    ['/memory/captures', true, false],
    ['/settings/profile', false, false],
    ['/entities/entity_123', false, true],
  ])('says where you are once on %s', (pathname, tabs, trail) => {
    navigation.pathname = pathname;
    render(
      <MobileNavProvider>
        <MainShell>
          <div>Shell content</div>
        </MainShell>
      </MobileNavProvider>
    );

    const landmark = (name: string) => screen.queryByRole('navigation', { name });
    expect(Boolean(landmark('In this section'))).toBe(tabs);
    expect(Boolean(landmark('Breadcrumb'))).toBe(trail);
  });

  it('opens each page at its top, and stays put within one', () => {
    navigation.pathname = '/tasks';
    const shell = (content: string) => (
      <MobileNavProvider>
        <MainShell>
          <div>{content}</div>
        </MainShell>
      </MobileNavProvider>
    );
    const { rerender } = render(shell('Tasks'));
    const scroller = screen.getByRole('main').parentElement as HTMLElement;
    const scrollTo = vi.fn();
    scroller.scrollTo = scrollTo;

    rerender(shell('Tasks, one more'));
    expect(scrollTo).not.toHaveBeenCalled();

    navigation.pathname = '/projects';
    rerender(shell('Projects'));
    expect(scrollTo).toHaveBeenCalledExactlyOnceWith({ top: 0 });
  });

  it('shows a project-load failure without rendering the unscoped page', () => {
    hooks.useProjectContext.mockReturnValue({
      selectedProjects: [],
      isAll: false,
      toggleProject: vi.fn(),
      setProjects: vi.fn(),
      selectProject: vi.fn(),
      clearProjects: vi.fn(),
      contextEnabled: true,
      scopeReady: false,
      scopeError: true,
    });
    render(
      <MobileNavProvider>
        <MainShell>
          <div>Shell content</div>
        </MainShell>
      </MobileNavProvider>
    );
    expect(screen.queryByText('Shell content')).not.toBeInTheDocument();
    expect(screen.getByText("your projects didn't load.")).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'try again' })).toBeInTheDocument();
  });

  it('holds the page until a project scope exists, then renders it', () => {
    hooks.useProjectContext.mockReturnValue({
      selectedProjects: [],
      isAll: false,
      toggleProject: vi.fn(),
      setProjects: vi.fn(),
      selectProject: vi.fn(),
      clearProjects: vi.fn(),
      contextEnabled: true,
      scopeReady: false,
    });

    const { rerender } = render(
      <MobileNavProvider>
        <MainShell>
          <div>Shell content</div>
        </MainShell>
      </MobileNavProvider>
    );

    expect(screen.queryByText('Shell content')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Choosing a project')).toBeInTheDocument();

    hooks.useProjectContext.mockReturnValue({
      selectedProjects: ['project_123'],
      isAll: false,
      toggleProject: vi.fn(),
      setProjects: vi.fn(),
      selectProject: vi.fn(),
      clearProjects: vi.fn(),
      contextEnabled: true,
      scopeReady: true,
    });
    rerender(
      <MobileNavProvider>
        <MainShell>
          <div>Shell content</div>
        </MainShell>
      </MobileNavProvider>
    );

    expect(screen.getByText('Shell content')).toBeInTheDocument();
  });

  it('opens the omnibox from the header search control', async () => {
    const { user } = render(
      <MobileNavProvider>
        <MainShell>
          <div>Shell content</div>
        </MainShell>
      </MobileNavProvider>
    );

    await user.click(screen.getByRole('button', { name: /search knowledge/i }));

    expect(screen.getByRole('dialog', { name: /command palette/i })).toBeInTheDocument();
  });

  it('omits capture from the global command palette', async () => {
    const { user } = render(
      <MobileNavProvider>
        <MainShell>
          <div>Shell content</div>
        </MainShell>
      </MobileNavProvider>
    );

    await user.keyboard('{Meta>}{Shift>}{k}{/Shift}{/Meta}');
    const palette = screen.getByRole('dialog', { name: /command palette/i });

    expect(
      within(palette).queryByRole('button', { name: /capture memory/i })
    ).not.toBeInTheDocument();
    expect(
      within(palette).queryByRole('option', { name: /capture memory/i })
    ).not.toBeInTheDocument();
  });
});
