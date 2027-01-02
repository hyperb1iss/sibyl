import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryStorage } from '@/test/memory-storage';
import { render, screen, within } from '@/test/utils';
import { MobileNavProvider, useMobileNav } from './mobile-nav-context';
import { Sidebar } from './sidebar';
import { SIDEBAR_COLLAPSED_STORAGE_KEY, setSidebarCollapsed } from './sidebar-collapse';

const counts = vi.hoisted(() => ({ tasks: 15, memory: 48 }) as Record<string, number>);
vi.mock('./use-nav-counts', () => ({ useNavCounts: () => counts }));

function renderSidebar() {
  return render(
    <MobileNavProvider>
      <Sidebar />
    </MobileNavProvider>
  );
}

function OpenDrawer() {
  const { toggle } = useMobileNav();
  return (
    <button type="button" onClick={toggle}>
      open the drawer
    </button>
  );
}

function desktopRail() {
  const rail = document.getElementById('app-sidebar');
  if (!rail) throw new Error('desktop sidebar rail not rendered');
  return rail;
}

describe('Sidebar', () => {
  beforeEach(() => {
    vi.stubGlobal('localStorage', createMemoryStorage());
    // The store keeps its value in module memory across tests; start expanded.
    setSidebarCollapsed(false);
    document.documentElement.removeAttribute('data-sidebar');
    document.documentElement.removeAttribute('data-sidebar-hydrated');
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('does not render a capture launcher in navigation chrome', () => {
    renderSidebar();

    expect(screen.queryByRole('button', { name: /capture memory/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/quick capture/i)).not.toBeInTheDocument();
  });

  it('lists the areas of the app in order, with counts of what is in them', () => {
    renderSidebar();
    const nav = within(desktopRail()).getByRole('navigation');

    expect(
      within(nav)
        .getAllByRole('link')
        .map(link => link.textContent)
    ).toEqual(['Home', 'Tasks15', 'Memory48', 'Projects', 'Graph', 'Team', 'Sources']);
  });

  it('leaves settings and the theme to the menu behind your name', () => {
    renderSidebar();
    const rail = within(desktopRail());

    expect(rail.queryByRole('link', { name: /settings/i })).not.toBeInTheDocument();
    expect(rail.queryByRole('button', { name: /theme/i })).not.toBeInTheDocument();
  });

  it('keeps the focus on the fold button, which moves when it is pressed', async () => {
    const { user } = renderSidebar();

    screen.getByRole('button', { name: 'Collapse sidebar' }).focus();
    await user.keyboard('{Enter}');
    expect(screen.getByRole('button', { name: 'Expand sidebar' })).toHaveFocus();

    await user.keyboard('{Enter}');
    expect(screen.getByRole('button', { name: 'Collapse sidebar' })).toHaveFocus();

    // A shortcut moves the button too.
    await user.keyboard('[[');
    expect(screen.getByRole('button', { name: 'Expand sidebar' })).toHaveFocus();

    await user.keyboard('{Meta>}b{/Meta}');
    expect(screen.getByRole('button', { name: 'Collapse sidebar' })).toHaveFocus();
  });

  it('leaves the focus where it is when a shortcut folds the rail', async () => {
    const { user } = renderSidebar();
    const memory = screen.getAllByRole('link', { name: /memory/i })[0];

    memory.focus();
    await user.keyboard('[[');

    expect(desktopRail()).toHaveAttribute('data-collapsed');
    expect(memory).toHaveFocus();
  });

  it('cycles the theme once per press of Cmd+Shift+L, also over an open drawer', async () => {
    const { user } = render(
      <MobileNavProvider>
        <OpenDrawer />
        <Sidebar />
      </MobileNavProvider>
    );
    await user.click(screen.getByRole('button', { name: 'open the drawer' }));
    expect(screen.getByRole('button', { name: 'Close navigation' })).toBeInTheDocument();

    await user.keyboard('{Meta>}{Shift>}l{/Shift}{/Meta}');
    expect(window.localStorage.getItem('sibyl-theme')).toBe('neon');
    await user.keyboard('{Meta>}{Shift>}l{/Shift}{/Meta}');
    expect(window.localStorage.getItem('sibyl-theme')).toBe('dawn');
  });

  it('collapses to an icon rail, persists, and marks the document as hydrated', async () => {
    const { user } = renderSidebar();
    const rail = desktopRail();

    expect(rail).not.toHaveAttribute('data-collapsed');
    expect(document.documentElement).toHaveAttribute('data-sidebar-hydrated');

    await user.click(screen.getByRole('button', { name: 'Collapse sidebar' }));

    expect(rail).toHaveAttribute('data-collapsed');
    expect(window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY)).toBe('true');
    expect(document.documentElement).toHaveAttribute('data-sidebar', 'collapsed');
    // Links keep an accessible name when only their icons show.
    expect(within(rail).getByRole('link', { name: /tasks/i })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Expand sidebar' }));
    expect(rail).not.toHaveAttribute('data-collapsed');
    expect(window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY)).toBe('false');
  });

  it('restores the persisted collapsed state on mount', () => {
    window.localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE_KEY, 'true');
    renderSidebar();

    expect(desktopRail()).toHaveAttribute('data-collapsed');
    expect(screen.getByRole('button', { name: 'Expand sidebar' })).toBeInTheDocument();
  });

  it('keeps toggling in memory when storage throws', async () => {
    const memory = createMemoryStorage();
    const denied = () => {
      throw new Error('storage denied');
    };
    // Only the sidebar key is poisoned; the theme provider reads storage too.
    vi.stubGlobal('localStorage', {
      ...memory,
      getItem: (key: string) =>
        key === SIDEBAR_COLLAPSED_STORAGE_KEY ? denied() : memory.getItem(key),
      setItem: (key: string, value: string) =>
        key === SIDEBAR_COLLAPSED_STORAGE_KEY ? denied() : memory.setItem(key, value),
    });

    const { user } = renderSidebar();
    const rail = desktopRail();
    expect(rail).not.toHaveAttribute('data-collapsed');

    await user.click(screen.getByRole('button', { name: 'Collapse sidebar' }));
    expect(rail).toHaveAttribute('data-collapsed');
    expect(document.documentElement).toHaveAttribute('data-sidebar', 'collapsed');

    await user.keyboard('[[');
    expect(rail).not.toHaveAttribute('data-collapsed');
    expect(document.documentElement).not.toHaveAttribute('data-sidebar');
  });

  it('toggles the rail from the keyboard with Cmd+B and [', async () => {
    const { user } = renderSidebar();
    const rail = desktopRail();

    await user.keyboard('{Meta>}b{/Meta}');
    expect(rail).toHaveAttribute('data-collapsed');

    await user.keyboard('[[');
    expect(rail).not.toHaveAttribute('data-collapsed');
  });
});
