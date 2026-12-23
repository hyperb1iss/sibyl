import { beforeEach, describe, expect, it, vi } from 'vitest';
import { LayoutDashboard } from '@/components/ui/icons';
import { render, screen } from '@/test/utils';
import { NavLink } from './nav-link';

const navigationState = vi.hoisted(() => ({
  pathname: '/dashboard',
  searchParams: new URLSearchParams(),
}));

vi.mock('next/navigation', () => ({
  usePathname: () => navigationState.pathname,
  useSearchParams: () => navigationState.searchParams,
}));

describe('NavLink', () => {
  beforeEach(() => {
    navigationState.pathname = '/dashboard';
    navigationState.searchParams = new URLSearchParams();
  });

  it('shows a count without putting it in the accessible name', () => {
    render(
      <NavLink href="/tasks" icon={LayoutDashboard} count={1204}>
        Tasks
      </NavLink>
    );

    expect(screen.getByText('1,204')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Tasks' })).toBeInTheDocument();
  });

  it('preserves project context by default', () => {
    navigationState.searchParams = new URLSearchParams('projects=proj-a');

    render(
      <NavLink href="/tasks" icon={LayoutDashboard}>
        Tasks
      </NavLink>
    );

    expect(screen.getByRole('link', { name: 'Tasks' })).toHaveAttribute(
      'href',
      '/tasks?projects=proj-a'
    );
  });

  it('can opt out of project context preservation', () => {
    navigationState.searchParams = new URLSearchParams('projects=proj-a');

    render(
      <NavLink href="/settings/profile" icon={LayoutDashboard} preserveProjectsContext={false}>
        Profile
      </NavLink>
    );

    expect(screen.getByRole('link', { name: 'Profile' })).toHaveAttribute(
      'href',
      '/settings/profile'
    );
  });
});

describe('NavLink rail mode', () => {
  beforeEach(() => {
    navigationState.pathname = '/tasks';
    navigationState.searchParams = new URLSearchParams();
  });

  it('keeps an accessible name and marks the active page when collapsed', () => {
    render(
      <NavLink href="/tasks" icon={LayoutDashboard} collapsed>
        Tasks
      </NavLink>
    );

    const link = screen.getByRole('link', { name: 'Tasks' });
    expect(link).toHaveAttribute('aria-current', 'page');
    expect(screen.getByText('Tasks')).toHaveClass('sr-only');
  });
});
