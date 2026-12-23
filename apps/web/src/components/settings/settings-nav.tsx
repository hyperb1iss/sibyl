'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { useState } from 'react';
import { NavArrowDown } from '@/components/ui/icons';
import { useMe } from '@/lib/hooks/auth';

interface NavGroup {
  id: string;
  label: string;
  items: { label: string; href: string }[];
}

const GROUPS: NavGroup[] = [
  {
    id: 'account',
    label: 'Your account',
    items: [
      { label: 'profile', href: '/settings/profile' },
      { label: 'theme', href: '/settings/preferences' },
      { label: 'security', href: '/settings/security' },
    ],
  },
  {
    id: 'organization',
    label: 'Your organization',
    items: [
      { label: 'organizations', href: '/settings/organizations' },
      { label: 'teams', href: '/settings/teams' },
      { label: 'data', href: '/settings/data' },
    ],
  },
];

const AI_MODELS = '/settings/admin/ai';

const ADMIN_GROUP: NavGroup = {
  id: 'server',
  label: 'This server',
  items: [
    { label: 'AI models', href: AI_MODELS },
    { label: 'audit log', href: '/settings/admin/audit' },
    { label: 'backups', href: '/settings/admin/backups' },
    { label: 'system', href: '/settings/admin/system' },
  ],
};

/** A column of words beside the page, or on a phone one bar that opens into tiles. */
export function SettingsNav() {
  const pathname = usePathname();
  const { data: me } = useMe();
  const [open, setOpen] = useState(false);
  const isAdmin = me?.org_role === 'owner' || me?.org_role === 'admin';
  // The keys and models are the whole server's, which an organization's owner may not run.
  const serverItems = ADMIN_GROUP.items.filter(
    item => item.href !== AI_MODELS || me?.user.is_admin === true
  );
  const groups = isAdmin ? [...GROUPS, { ...ADMIN_GROUP, items: serverItems }] : GROUPS;

  return (
    <nav aria-label="Settings">
      <button
        type="button"
        aria-expanded={open}
        aria-controls="settings-pages"
        onClick={() => setOpen(value => !value)}
        className="flex min-h-13 w-full items-center justify-between bg-sc-bg-elevated px-5 text-lg font-semibold font-wide -outline-offset-3 md:hidden"
      >
        all settings
        <NavArrowDown
          width={20}
          height={20}
          className={`text-sc-fg-muted transition-transform duration-100 ${open ? 'rotate-180' : ''}`}
        />
      </button>
      <div
        id="settings-pages"
        className={`${open ? 'grid' : 'hidden'} mt-1 grid-cols-2 gap-1 md:mt-0 md:flex md:flex-col md:gap-7`}
      >
        {groups.map(group => (
          <ul key={group.id} aria-label={group.label} className="contents md:block">
            {group.items.map(item => {
              const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
              return (
                <li key={item.href}>
                  <Link
                    href={item.href}
                    aria-current={active ? 'page' : undefined}
                    onClick={() => setOpen(false)}
                    className={`flex min-h-11.5 items-center px-4.5 text-lg font-semibold font-wide -outline-offset-3 transition-colors duration-100 ${
                      active
                        ? 'bg-fill-magenta text-fill-ink'
                        : 'text-sc-fg-primary hover:bg-sc-bg-surface max-md:bg-sc-bg-elevated'
                    }`}
                  >
                    {item.label}
                  </Link>
                </li>
              );
            })}
          </ul>
        ))}
      </div>
    </nav>
  );
}
