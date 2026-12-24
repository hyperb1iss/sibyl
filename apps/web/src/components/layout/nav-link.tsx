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
  preserveProjectsContext?: boolean;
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
  preserveProjectsContext = true,
  collapsed = false,
  onClick,
}: NavLinkProps) {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const active = isActive ?? pathname === href;

  const link = (
    <Link
      href={
        preserveProjectsContext ? withProjectsContext(href, searchParams.get('projects')) : href
      }
      onClick={onClick}
      aria-current={active ? 'page' : undefined}
      className={`flex min-h-11.5 items-center text-lg font-semibold font-wide -outline-offset-3 transition-colors duration-100 ${
        collapsed ? 'justify-center' : 'gap-3.5 px-5.5'
      } ${active ? 'bg-fill-magenta text-fill-ink' : 'text-sc-fg-primary hover:bg-sc-bg-surface'}`}
    >
      {collapsed ? (
        <>
          <Icon width={22} height={22} />
          <span className="sr-only">{children}</span>
        </>
      ) : (
        <>
          <Icon width={20} height={20} strokeWidth={1.9} aria-hidden="true" className="shrink-0" />
          <span className="flex-1 whitespace-nowrap lowercase">{children}</span>
          {count !== undefined && count > 0 && (
            <span
              aria-hidden="true"
              className={`text-sm font-medium tabular-nums ${active ? '' : 'text-sc-fg-muted'}`}
            >
              {count.toLocaleString('en-US')}
            </span>
          )}
        </>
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
