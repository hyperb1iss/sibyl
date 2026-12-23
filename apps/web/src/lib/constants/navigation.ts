import {
  AntennaSignal,
  BookOpen,
  Boxes,
  Database,
  FileText,
  FolderKanban,
  type IconComponent,
  Layers,
  LayoutDashboard,
  ListTodo,
  Network,
  Search,
  Settings,
  Users,
} from '@/components/ui/icons';

export interface NavigationItem {
  name: string;
  href: string;
  icon: IconComponent;
}

/** One entry in the sidebar, and every route that lives under it. */
export interface NavigationArea extends NavigationItem {
  id: string;
  /** Sibling pages in this area, shown as tabs across the top of each. */
  tabs?: { label: string; href: string }[];
}

export interface RouteConfigItem {
  label: string;
  href: string;
  icon: IconComponent;
}

/** Every top-level path segment, for breadcrumbs and the command palette. */
export const ROUTE_CONFIG: Record<string, RouteConfigItem> = {
  '': { label: 'Home', href: '/', icon: LayoutDashboard },
  tasks: { label: 'Tasks', href: '/tasks', icon: ListTodo },
  memory: { label: 'Memory', href: '/memory', icon: Database },
  projects: { label: 'Projects', href: '/projects', icon: FolderKanban },
  epics: { label: 'Epics', href: '/epics', icon: Layers },
  graph: { label: 'Graph', href: '/graph', icon: Network },
  team: { label: 'Team', href: '/team', icon: Users },
  net: { label: 'Messages', href: '/net', icon: AntennaSignal },
  sources: { label: 'Sources', href: '/sources', icon: BookOpen },
  entities: { label: 'Browse', href: '/entities', icon: Boxes },
  search: { label: 'Search', href: '/search', icon: Search },
  settings: { label: 'Settings', href: '/settings', icon: Settings },
  archive: { label: 'Memory Captures', href: '/archive', icon: FileText },
};

/** Every page worth jumping to. `/archive` is only a redirect. */
export const NAVIGATION: NavigationItem[] = Object.values(ROUTE_CONFIG)
  .filter(route => route.href !== '/archive')
  .map(route => ({ name: route.label, href: route.href, icon: route.icon }));

function area(segment: string, tabs?: NavigationArea['tabs']): NavigationArea {
  const route = ROUTE_CONFIG[segment];
  return { id: segment || 'home', name: route.label, href: route.href, icon: route.icon, tabs };
}

/** The sidebar, top to bottom. */
export const NAVIGATION_AREAS: NavigationArea[] = [
  area(''),
  area('tasks'),
  area('memory', [
    { label: 'Latest', href: '/memory' },
    { label: 'Browse', href: '/entities' },
    { label: 'Captures', href: '/memory/captures' },
    { label: 'Activity', href: '/memory/activity' },
  ]),
  area('projects', [
    { label: 'Projects', href: '/projects' },
    { label: 'Epics', href: '/epics' },
  ]),
  area('graph'),
  area('team', [
    { label: 'People', href: '/team' },
    { label: 'Messages', href: '/net' },
    { label: 'Handoffs', href: '/net/continuity' },
  ]),
  area('sources'),
];

/** Settings sits apart, at the foot of the sidebar. */
export const SETTINGS_AREA: NavigationArea = area('settings');

function isUnder(pathname: string, href: string): boolean {
  if (href === '/') return pathname === '/';
  return pathname === href || pathname.startsWith(`${href}/`);
}

/** Whether a path belongs to an area, through its own route or one of its tabs. */
export function isInArea(pathname: string, target: NavigationArea): boolean {
  return [target.href, ...(target.tabs?.map(tab => tab.href) ?? [])].some(href =>
    isUnder(pathname, href)
  );
}

/** The tabs to show on a path: only on the pages the tabs point at. */
export function tabsFor(pathname: string): NavigationArea['tabs'] {
  return NAVIGATION_AREAS.find(item => item.tabs?.some(tab => tab.href === pathname))?.tabs;
}

/**
 * Scope a link to projects through the `projects` parameter the global project
 * filter reads (comma-separated IDs). A link that already names its projects
 * keeps them, so an explicit project target wins over the ambient selection.
 */
export function withProjectsContext(href: string, projects: string | null): string {
  const [, query = ''] = href.split('?');
  if (!projects || new URLSearchParams(query).has('projects')) {
    return href;
  }

  const separator = href.includes('?') ? '&' : '?';
  return `${href}${separator}projects=${projects}`;
}
