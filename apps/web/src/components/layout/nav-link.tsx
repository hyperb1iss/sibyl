'use client';

import Link from 'next/link';
import { usePathname, useSearchParams } from 'next/navigation';
import type { IconComponent } from '@/components/ui/icons';
import { Tooltip } from '@/components/ui/tooltip';
import { withProjectsContext } from '@/lib/constants/navigation';

interface NavLinkProps {
  href: string;
  icon: IconComponent;
  children: React.ReactNode;
  /** Shown at the end of the row. */
  count?: number;
  isActive?: boolean;
  /** Icon-only rail: the label moves to a tooltip and screen-reader text. */
  collapsed?: boolean;
  onClick?: () => void;
}

export function NavLink({
  href,
  icon: Icon,
  children,
  count,
  isActive,
  collapsed = false,
  onClick,
}: NavLinkProps) {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const active = isActive ?? pathname === href;

  const link = (
    <Link
      href={withProjectsContext(href, searchParams.get('projects'))}
      onClick={onClick}
      aria-current={active ? 'page' : undefined}
      className={`flex min-h-11.5 items-center gap-3.5 px-5.5 text-lg font-semibold font-wide -outline-offset-3 transition-colors duration-100 ${
        active ? 'bg-fill-magenta text-fill-ink' : 'text-sc-fg-primary hover:bg-sc-bg-surface'
      }`}
    >
      <Icon width={20} height={20} strokeWidth={1.9} aria-hidden="true" className="shrink-0" />
      <span className={collapsed ? 'sr-only' : 'flex-1 whitespace-nowrap lowercase'}>
        {children}
      </span>
      {!collapsed && count !== undefined && count > 0 && (
        <span
          aria-hidden="true"
          className={`text-sm font-medium tabular-nums ${active ? '' : 'text-sc-fg-muted'}`}
        >
          {count.toLocaleString('en-US')}
        </span>
      )}
    </Link>
  );

  if (!collapsed) return link;

  return (
    <Tooltip content={children} side="right">
      {link}
    </Tooltip>
  );
}
