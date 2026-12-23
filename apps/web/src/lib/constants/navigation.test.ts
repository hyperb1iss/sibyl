import { describe, expect, it } from 'vitest';

import {
  isInArea,
  NAVIGATION,
  NAVIGATION_AREAS,
  ROUTE_CONFIG,
  tabsFor,
  withProjectsContext,
} from './navigation';

const areaFor = (pathname: string) =>
  NAVIGATION_AREAS.filter(area => isInArea(pathname, area)).map(area => area.id);

describe('navigation constants', () => {
  it('keeps every page reachable from the command palette', () => {
    const hrefs = NAVIGATION.map(item => item.href);
    for (const href of ['/', '/epics', '/entities', '/memory', '/net', '/search', '/settings']) {
      expect(hrefs).toContain(href);
    }
  });

  it('keeps the legacy archive path out of navigation', () => {
    expect(ROUTE_CONFIG.archive).toMatchObject({ label: 'Memory Captures', href: '/archive' });
    expect(NAVIGATION.map(item => item.href)).not.toContain('/archive');
  });

  it('does not expose a dead top-level documents route', () => {
    expect(ROUTE_CONFIG.documents).toBeUndefined();
  });

  it('preserves project context when navigating', () => {
    expect(withProjectsContext('/tasks', 'proj-a,proj-b')).toBe('/tasks?projects=proj-a,proj-b');
    expect(withProjectsContext('/search?view=all', 'proj-a')).toBe(
      '/search?view=all&projects=proj-a'
    );
    expect(withProjectsContext('/graph', null)).toBe('/graph');
  });

  it('keeps a link that already targets projects over the ambient selection', () => {
    expect(withProjectsContext('/tasks?projects=proj-a', 'proj-b')).toBe('/tasks?projects=proj-a');
    expect(withProjectsContext('/epics?status=planning&projects=proj-a', 'proj-b')).toBe(
      '/epics?status=planning&projects=proj-a'
    );
  });
});

describe('navigation areas', () => {
  it('lists seven places, home first', () => {
    expect(NAVIGATION_AREAS.map(area => area.id)).toEqual([
      'home',
      'tasks',
      'memory',
      'projects',
      'graph',
      'team',
      'sources',
    ]);
  });

  it('puts every page in exactly one area, detail pages included', () => {
    expect(areaFor('/')).toEqual(['home']);
    expect(areaFor('/tasks/task_1')).toEqual(['tasks']);
    expect(areaFor('/entities/ent_1')).toEqual(['memory']);
    expect(areaFor('/memory/synthesize')).toEqual(['memory']);
    expect(areaFor('/epics/epic_1')).toEqual(['projects']);
    expect(areaFor('/net')).toEqual(['team']);
    expect(areaFor('/sources/src_1')).toEqual(['sources']);
    expect(areaFor('/settings/profile')).toEqual([]);
  });

  it('does not match a path that only shares a prefix', () => {
    expect(areaFor('/teamwork')).toEqual([]);
  });

  it('shows tabs on the pages they point at and nowhere deeper', () => {
    expect(tabsFor('/net')?.map(tab => tab.href)).toEqual(['/team', '/net', '/net/continuity']);
    expect(tabsFor('/entities')?.map(tab => tab.href)).toEqual([
      '/memory',
      '/entities',
      '/memory/captures',
      '/memory/activity',
    ]);
    expect(tabsFor('/entities/ent_1')).toBeUndefined();
    expect(tabsFor('/')).toBeUndefined();
  });
});
