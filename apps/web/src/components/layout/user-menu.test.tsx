import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryStorage } from '@/test/memory-storage';
import { render, screen } from '@/test/utils';
import { UserMenu } from './user-menu';

const hooks = vi.hoisted(() => ({
  useMe: vi.fn(),
  useOrgs: vi.fn(),
  useSwitchOrg: vi.fn(),
}));

vi.mock('@/lib/hooks/auth', () => ({
  useMe: hooks.useMe,
  useOrgs: hooks.useOrgs,
  useSwitchOrg: hooks.useSwitchOrg,
}));

const navigationState = vi.hoisted(() => ({ pathname: '/' }));
vi.mock('next/navigation', () => ({
  usePathname: () => navigationState.pathname,
  useRouter: () => ({ push: vi.fn(), refresh: vi.fn() }),
}));

const ada = { id: 'user_1', name: 'Ada', email: 'ada@example.com', avatar_url: null };

describe('UserMenu', () => {
  beforeEach(() => {
    navigationState.pathname = '/';
    hooks.useOrgs.mockReturnValue({ data: { orgs: [] } });
    hooks.useSwitchOrg.mockReturnValue({ mutateAsync: vi.fn(), isPending: false });
  });

  it('shows a placeholder, not a sign-in link, while the profile loads', () => {
    hooks.useMe.mockReturnValue({ data: undefined, isLoading: true });

    render(<UserMenu />);

    expect(screen.getByRole('status', { name: 'Loading account' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'sign in' })).not.toBeInTheDocument();
  });

  it('offers sign-in once the profile request finishes without a user', () => {
    hooks.useMe.mockReturnValue({ data: undefined, isLoading: false });

    render(<UserMenu />);

    expect(screen.getByRole('link', { name: 'sign in' })).toHaveAttribute('href', '/login');
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('opens the account menu for a signed-in user', () => {
    hooks.useMe.mockReturnValue({
      data: {
        user: { id: 'user_1', name: 'Ada', email: 'ada@example.com', avatar_url: null },
        organization: null,
      },
      isLoading: false,
    });

    render(<UserMenu />);

    expect(screen.getByRole('button', { name: 'Open user menu' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'sign in' })).not.toBeInTheDocument();
  });

  it('says when a choice leads away, so the menu over a phone can close', async () => {
    const switchTo = vi.fn().mockResolvedValue(undefined);
    hooks.useSwitchOrg.mockReturnValue({ mutateAsync: switchTo, isPending: false });
    hooks.useOrgs.mockReturnValue({
      data: {
        orgs: [
          { slug: 'acme', name: 'Acme' },
          { slug: 'home', name: 'Home' },
        ],
      },
    });
    hooks.useMe.mockReturnValue({
      data: {
        user: { id: 'user_1', name: 'Ada', email: 'ada@example.com', avatar_url: null },
        organization: { slug: 'acme', name: 'Acme' },
      },
      isLoading: false,
    });
    const onNavigate = vi.fn();
    const { user } = render(<UserMenu onNavigate={onNavigate} />);

    await user.click(screen.getByRole('button', { name: 'Open user menu' }));
    await user.click(await screen.findByRole('menuitem', { name: 'settings' }));
    expect(onNavigate).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Open user menu' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Home' }));
    expect(switchTo).toHaveBeenCalledWith('home');
    await vi.waitFor(() => expect(onNavigate).toHaveBeenCalledTimes(2));
  });

  it('leads to settings, and shows when you are there', async () => {
    hooks.useMe.mockReturnValue({ data: { user: ada, organization: null }, isLoading: false });
    navigationState.pathname = '/settings/teams';
    const { user } = render(<UserMenu />);
    const trigger = screen.getByRole('button', { name: 'Open user menu' });
    expect(trigger).toHaveClass('bg-fill-magenta');

    await user.click(trigger);
    const settings = await screen.findByRole('menuitem', { name: 'settings' });
    expect(settings).toHaveAttribute('href', '/settings');
    expect(settings).toHaveAttribute('aria-current', 'page');
  });

  it('changes the theme and stays open to show it', async () => {
    vi.stubGlobal('localStorage', createMemoryStorage());
    hooks.useMe.mockReturnValue({ data: { user: ada, organization: null }, isLoading: false });
    const { user } = render(<UserMenu />);

    await user.click(screen.getByRole('button', { name: 'Open user menu' }));
    expect(await screen.findByRole('menuitemradio', { name: 'system' })).toBeChecked();

    await user.click(screen.getByRole('menuitemradio', { name: 'dawn' }));
    expect(screen.getByRole('menuitemradio', { name: 'dawn' })).toBeChecked();
    expect(document.documentElement).toHaveAttribute('data-theme', 'dawn');
    vi.unstubAllGlobals();
  });
});
