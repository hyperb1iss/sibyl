'use client';

import Link from 'next/link';
import { usePathname, useSearchParams } from 'next/navigation';
import { memo, useMemo } from 'react';
import { ChevronRight } from '@/components/ui/icons';
import { ROUTE_CONFIG, withProjectsContext } from '@/lib/constants/navigation';
import { type BreadcrumbItem, useBreadcrumbOverride, useSetBreadcrumb } from './breadcrumb-context';

export { ROUTE_CONFIG } from '@/lib/constants/navigation';
export type { BreadcrumbItem } from './breadcrumb-context';
export { useSetBreadcrumb } from './breadcrumb-context';

/** Home, then every part of the path that is a page of its own. */
function crumbsFromPath(pathname: string): BreadcrumbItem[] {
  const segments = pathname.split('/').filter(Boolean);
  return [
    { label: ROUTE_CONFIG[''].label, href: ROUTE_CONFIG[''].href },
    ...segments.map((segment, index) => {
      const route = ROUTE_CONFIG[segment];
      return route
        ? { label: route.label, href: `/${segments.slice(0, index + 1).join('/')}` }
        : { label: segment };
    }),
  ];
}

/**
 * The way back up from a page. It leaves out home, which the sidebar has, and
 * the page itself, whose own title says where you are.
 */
export const Breadcrumb = memo(function Breadcrumb({ className = '' }: { className?: string }) {
  const pathname = usePathname();
  const projects = useSearchParams().get('projects');
  const override = useBreadcrumbOverride();
  const above = (override ?? crumbsFromPath(pathname)).slice(1, -1);

  if (above.length === 0) return null;

  return (
    <nav
      aria-label="Breadcrumb"
      className={`flex min-h-11 items-center gap-2 text-lg text-sc-fg-muted ${className}`}
    >
      {above.map((crumb, index) => (
        <span
          key={`${crumb.href}:${crumb.label}`}
          className="flex min-w-0 shrink-0 items-center gap-2 last:shrink"
        >
          {index > 0 && (
            <ChevronRight width={14} height={14} className="shrink-0" aria-hidden="true" />
          )}
          {crumb.href ? (
            <Link
              href={withProjectsContext(crumb.href, projects)}
              className={`flex min-h-11 min-w-0 items-center -outline-offset-3 hover:text-sc-fg-primary ${
                crumb.isName ? '' : 'lowercase'
              }`}
            >
              <span className="truncate">{crumb.label}</span>
            </Link>
          ) : (
            <span className="truncate">{crumb.label}</span>
          )}
        </span>
      ))}
    </nav>
  );
});

/**
 * Context-aware breadcrumb for entity detail pages.
 *
 * Pages call this in render. It hands the trail to the layout's breadcrumb
 * through context and renders nothing itself.
 */
interface EntityBreadcrumbProps {
  entityType: 'project' | 'epic' | 'task' | 'entity' | 'source';
  entityName: string;
  parentProject?: { id: string; name: string };
}

export function EntityBreadcrumb({ entityType, entityName, parentProject }: EntityBreadcrumbProps) {
  const items = useMemo<BreadcrumbItem[]>(() => {
    const result: BreadcrumbItem[] = [
      { label: ROUTE_CONFIG[''].label, href: ROUTE_CONFIG[''].href },
    ];

    if (entityType === 'task') {
      result.push({
        label: ROUTE_CONFIG.tasks.label,
        href: ROUTE_CONFIG.tasks.href,
      });
      if (parentProject) {
        result.push({
          label: parentProject.name,
          isName: true,
          href: withProjectsContext(ROUTE_CONFIG.tasks.href, parentProject.id),
        });
      }
    } else if (entityType === 'epic') {
      result.push({
        label: ROUTE_CONFIG.epics.label,
        href: ROUTE_CONFIG.epics.href,
      });
      if (parentProject) {
        result.push({
          label: parentProject.name,
          isName: true,
          href: withProjectsContext(ROUTE_CONFIG.epics.href, parentProject.id),
        });
      }
    } else if (entityType === 'project') {
      result.push({
        label: ROUTE_CONFIG.projects.label,
        href: ROUTE_CONFIG.projects.href,
      });
    } else if (entityType === 'entity') {
      result.push({
        label: ROUTE_CONFIG.entities.label,
        href: ROUTE_CONFIG.entities.href,
      });
    } else if (entityType === 'source') {
      result.push({
        label: ROUTE_CONFIG.sources.label,
        href: ROUTE_CONFIG.sources.href,
      });
    }

    result.push({ label: entityName });
    return result;
  }, [entityType, entityName, parentProject]);

  useSetBreadcrumb(items);
  return null;
}
