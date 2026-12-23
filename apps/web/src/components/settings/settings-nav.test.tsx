import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';

const useMe = vi.hoisted(() => vi.fn());
const usePathname = vi.hoisted(() => vi.fn());

vi.mock('@/lib/hooks/auth', () => ({ useMe }));
vi.mock('next/navigation', () => ({ usePathname }));

import { SettingsNav } from './settings-nav';

describe('SettingsNav', () => {
  beforeEach(() => {
    usePathname.mockReturnValue('/settings/security');
    useMe.mockReturnValue({ data: { org_role: 'member', user: { is_admin: false } } });
  });

  it('marks the page you are on', () => {
    render(<SettingsNav />);

    expect(screen.getByRole('link', { name: 'security', hidden: true })).toHaveAttribute(
      'aria-current',
      'page'
    );
    expect(screen.getByRole('link', { name: 'teams', hidden: true })).not.toHaveAttribute(
      'aria-current'
    );
  });

  it.each([
    ['member', false],
    ['admin', true],
    ['owner', true],
  ])('shows a %s the server pages: %s', (role, shown) => {
    useMe.mockReturnValue({ data: { org_role: role, user: { is_admin: false } } });
    render(<SettingsNav />);

    expect(screen.queryAllByRole('link', { name: 'backups', hidden: true })).toHaveLength(
      shown ? 1 : 0
    );
  });

  it.each([
    [true, 1],
    [false, 0],
  ])('shows AI models only to who runs the server: %s', (isAdmin, links) => {
    useMe.mockReturnValue({ data: { org_role: 'owner', user: { is_admin: isAdmin } } });
    render(<SettingsNav />);

    expect(screen.queryAllByRole('link', { name: 'AI models', hidden: true })).toHaveLength(links);
  });
});
