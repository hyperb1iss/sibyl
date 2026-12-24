'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useCallback } from 'react';
import { PersonAvatar } from '@/components/team/person-avatar';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Check } from '@/components/ui/icons';
import { authApi } from '@/lib/api/auth';
import { APP_CONFIG } from '@/lib/constants/app';
import { useMe, useOrgs, useSwitchOrg } from '@/lib/hooks/auth';

export function UserMenu({
  collapsed = false,
  onNavigate,
}: {
  collapsed?: boolean;
  /** Called when a choice leads away, so a menu lying over the page can close. */
  onNavigate?: () => void;
}) {
  const router = useRouter();
  const { data: me, isLoading: meLoading } = useMe();
  const { data: orgsData } = useOrgs();
  const switchOrg = useSwitchOrg();

  const user = me?.user;
  const currentOrg = me?.organization;
  const orgs = orgsData?.orgs ?? [];

  const handleSignOut = useCallback(async () => {
    try {
      await authApi.logout();
      router.push('/login');
      router.refresh();
    } catch {
      // Still navigate to login on error
      router.push('/login');
    }
  }, [router]);

  const handleSwitchOrg = useCallback(
    async (slug: string) => {
      await switchOrg.mutateAsync(slug);
      onNavigate?.();
      router.refresh();
    },
    [switchOrg, router, onNavigate]
  );

  const row = `flex min-h-14 w-full items-center gap-3 -outline-offset-3 ${collapsed ? 'justify-center' : 'px-5.5'}`;

  if (!user) {
    // A profile still in flight is not a signed-out user; showing "Sign in"
    // here flashes a false logged-out state on every slow /auth/me.
    if (meLoading) {
      return (
        <div role="status" aria-label="Loading account" className={row}>
          <span className="hex w-7 animate-pulse bg-sc-bg-surface" />
        </div>
      );
    }

    return (
      <Link href="/login" className={`${row} font-semibold hover:bg-sc-bg-surface`}>
        Sign in
      </Link>
    );
  }

  const name = user.name || user.email || 'User';

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        aria-label="Open user menu"
        className={`${row} text-left transition-colors duration-100 hover:bg-sc-bg-surface data-[state=open]:bg-sc-bg-surface`}
      >
        <PersonAvatar name={name} seed={user.id} avatarUrl={user.avatar_url} />
        {!collapsed && (
          <span className="min-w-0 leading-tight">
            <span className="block truncate font-semibold">{name}</span>
            {currentOrg && currentOrg.name !== name && (
              <span className="block truncate text-sm text-sc-fg-muted">{currentOrg.name}</span>
            )}
          </span>
        )}
      </DropdownMenuTrigger>

      <DropdownMenuContent side="top" align="start" className="w-64">
        {user.email && <DropdownMenuLabel className="truncate">{user.email}</DropdownMenuLabel>}
        <DropdownMenuItem
          onSelect={() => {
            onNavigate?.();
            router.push('/settings/profile');
          }}
        >
          Your profile
        </DropdownMenuItem>

        {orgs.length > 1 && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuLabel>Switch organization</DropdownMenuLabel>
            {orgs.map(org => {
              const current = org.slug === currentOrg?.slug;
              return (
                <DropdownMenuItem
                  key={org.slug}
                  disabled={current || switchOrg.isPending}
                  onSelect={() => void handleSwitchOrg(org.slug)}
                  className={current ? 'data-[disabled]:opacity-100' : ''}
                >
                  <span className="min-w-0 flex-1 truncate">{org.name}</span>
                  {current && <Check width={18} height={18} aria-label="current" />}
                </DropdownMenuItem>
              );
            })}
          </>
        )}

        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <a href={APP_CONFIG.GITHUB_URL} target="_blank" rel="noopener noreferrer">
            Sibyl on GitHub
            <span className="ml-auto text-sm text-sc-fg-muted">v{APP_CONFIG.VERSION}</span>
          </a>
        </DropdownMenuItem>
        <DropdownMenuItem asChild>
          <a href={APP_CONFIG.SPONSOR_URL} target="_blank" rel="noopener noreferrer">
            Sponsor Sibyl
          </a>
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => void handleSignOut()}>Sign out</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
