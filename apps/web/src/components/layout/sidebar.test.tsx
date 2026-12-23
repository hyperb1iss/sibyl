import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@/test/utils';
import { MobileNavProvider } from './mobile-nav-context';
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

function desktopRail() {
  const rail = document.getElementById('app-sidebar');
  if (!rail) throw new Error('desktop sidebar rail not rendered');
  return rail;
}

// jsdom under Node 24 exposes no usable localStorage in this runner, so the
// suite stubs an in-memory Storage the same way welcome-banner.test does.
function createMemoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    get length() {
      return store.size;
    },
    clear: () => store.clear(),
    getItem: (key: string) => store.get(key) ?? null,
    key: (index: number) => [...store.keys()][index] ?? null,
    removeItem: (key: string) => {
      store.delete(key);
    },
    setItem: (key: string, value: string) => {
      store.set(key, String(value));
    },
  };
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

  it('keeps settings apart from the areas', () => {
    renderSidebar();
    const rail = within(desktopRail());

    const settings = rail.getByRole('link', { name: /settings/i });
    expect(settings).toHaveAttribute('href', '/settings');
    expect(rail.getByRole('navigation')).not.toContainElement(settings);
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
