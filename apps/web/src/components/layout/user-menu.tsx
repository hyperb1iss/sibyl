'use client';

import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { useCallback } from 'react';
import { PersonAvatar } from '@/components/team/person-avatar';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSegment,
  DropdownMenuSegments,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Check, Github, Heart, LogOut } from '@/components/ui/icons';
import { THEME_OPTIONS } from '@/components/ui/theme-options';
import { authApi } from '@/lib/api/auth';
import { APP_CONFIG } from '@/lib/constants/app';
import { isInArea, SETTINGS_AREA } from '@/lib/constants/navigation';
import { useMe, useOrgs, useSwitchOrg } from '@/lib/hooks/auth';
import { type ThemePreference, useTheme } from '@/lib/theme';

/** Puts the menu's icons and words under those of the sidebar it opens over. */
const ITEM = 'min-h-11 gap-3.5 px-4.5';
const ICON = { width: 20, height: 20, strokeWidth: 1.9, 'aria-hidden': true } as const;

function ThemeChoice() {
  const { preference, setPreference } = useTheme();
  return (
    <DropdownMenuSegments
      aria-label="Theme"
      value={preference}
      onValueChange={value => setPreference(value as ThemePreference)}
    >
      {THEME_OPTIONS.map(option => (
        <DropdownMenuSegment
          key={option.value}
          value={option.value}
          // Stay open, so that the choice can be seen and changed again.
          onSelect={event => event.preventDefault()}
        >
          {option.short}
        </DropdownMenuSegment>
      ))}
    </DropdownMenuSegments>
  );
}

export function UserMenu({
  collapsed = false,
  onNavigate,
}: {
  collapsed?: boolean;
  /** Called when a choice leads away, so a menu lying over the page can close. */
  onNavigate?: () => void;
}) {
  const router = useRouter();
  const inSettings = isInArea(usePathname(), SETTINGS_AREA);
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

  const row =
    'flex h-16 w-full items-center gap-2 px-4 -outline-offset-3 transition-colors duration-100';

  if (!user) {
    // A profile still in flight is not a signed-out user; showing "sign in"
    // here flashes a false logged-out state on every slow /auth/me.
    if (meLoading) {
      return (
        <div role="status" aria-label="Loading account" className={row}>
          <span className="hex w-8 shrink-0 animate-pulse bg-sc-bg-surface" />
        </div>
      );
    }

    return (
      <Link href="/login" className={`${row} font-semibold hover:bg-sc-bg-surface`}>
        sign in
      </Link>
    );
  }

  const name = user.name || user.email || 'User';
  const SettingsIcon = SETTINGS_AREA.icon;

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        aria-label="Open user menu"
        className={`${row} text-left ${
          inSettings
            ? 'bg-fill-magenta text-fill-ink'
            : 'hover:bg-sc-bg-surface data-[state=open]:bg-sc-bg-surface'
        }`}
      >
        <PersonAvatar name={name} seed={user.id} avatarUrl={user.avatar_url} onFill={inSettings} />
        {!collapsed && (
          <span className="min-w-0 leading-tight">
            <span className="block truncate font-semibold">{name}</span>
            {currentOrg && currentOrg.name !== name && (
              <span className={`block truncate text-sm ${inSettings ? '' : 'text-sc-fg-muted'}`}>
                {currentOrg.name}
              </span>
            )}
          </span>
        )}
      </DropdownMenuTrigger>

      <DropdownMenuContent side="top" align="start" className="w-72 md:w-53">
        {user.email && (
          <DropdownMenuLabel className="truncate px-4.5 py-2 text-sm font-normal">
            {user.email}
          </DropdownMenuLabel>
        )}
        <DropdownMenuItem asChild className={ITEM}>
          <Link
            href={SETTINGS_AREA.href}
            onClick={onNavigate}
            aria-current={inSettings ? 'page' : undefined}
          >
            <SettingsIcon {...ICON} />
            settings
          </Link>
        </DropdownMenuItem>

        {orgs.length > 1 && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuLabel className="px-4.5 text-sm font-normal">
              switch organization
            </DropdownMenuLabel>
            {orgs.map(org => {
              const current = org.slug === currentOrg?.slug;
              return (
                <DropdownMenuItem
                  key={org.slug}
                  disabled={current || switchOrg.isPending}
                  onSelect={() => void handleSwitchOrg(org.slug)}
                  className={`${ITEM} ${current ? 'data-[disabled]:opacity-100' : ''}`}
                >
                  <span className="min-w-0 flex-1 truncate">{org.name}</span>
                  {current && <Check width={18} height={18} aria-label="current" />}
                </DropdownMenuItem>
              );
            })}
          </>
        )}

        <ThemeChoice />
        <DropdownMenuItem asChild className={ITEM}>
          <a href={APP_CONFIG.GITHUB_URL} target="_blank" rel="noopener noreferrer">
            <Github {...ICON} />
            GitHub
            <span className="ml-auto text-sm text-sc-fg-muted">v{APP_CONFIG.VERSION}</span>
          </a>
        </DropdownMenuItem>
        <DropdownMenuItem asChild className={ITEM}>
          <a href={APP_CONFIG.SPONSOR_URL} target="_blank" rel="noopener noreferrer">
            <Heart {...ICON} />
            sponsor Sibyl
          </a>
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => void handleSignOut()} className={ITEM}>
          <LogOut {...ICON} />
          sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
