'use client';

import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { useCallback, useMemo, useState } from 'react';
import { TeamActivityView } from '@/components/team';
import type { TeamActivityWindow } from '@/lib/api/activity';
import { DEFAULT_TEAM_ACTIVITY_WINDOW, isTeamActivityWindow } from '@/lib/constants/activity';
import { useMe, useNetFeed, useNetPresence, useProjects, useTeamActivity } from '@/lib/hooks';
import { useNetDirectory } from '@/lib/hooks/net-identity';
import { useProjectContext, useProjectFilters } from '@/lib/project-context';

/**
 * Wires the People page to the URL and the app-wide project selection. The
 * window lives in `?window=`, the scope in the shared `?projects=` parameter
 * the header selector owns, so a copied link reopens the same view.
 */
export function TeamContent() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();

  const windowParam = searchParams.get('window');
  const activityWindow = isTeamActivityWindow(windowParam)
    ? windowParam
    : DEFAULT_TEAM_ACTIVITY_WINDOW;

  const { clearProjects, scopeReady } = useProjectContext();
  const projectFilters = useProjectFilters();
  // A selected person narrows the feed on the server, so it reaches past the
  // team-wide latest 100.
  const [personId, setPersonId] = useState<string | null>(null);
  // An unresolved scope would read every project; wait for the selection.
  const activity = useTeamActivity(
    { window: activityWindow, projectIds: projectFilters, actorId: personId ?? undefined },
    { enabled: scopeReady }
  );

  const { data: projectsData } = useProjects({ includeArchived: true });
  const { data: me } = useMe();
  const directory = useNetDirectory();
  const presence = useNetPresence();
  const { data: messages } = useNetFeed(null, null);
  const inboxes = useMemo(
    () => new Map([...(directory?.values() ?? [])].map(member => [member.user_id, member.inbox])),
    [directory]
  );

  const projectNames = useMemo(
    () =>
      Object.fromEntries((projectsData?.entities ?? []).map(project => [project.id, project.name])),
    [projectsData]
  );

  const setWindow = useCallback(
    (next: TeamActivityWindow) => {
      const params = new URLSearchParams(searchParams);
      params.set('window', next);
      router.replace(`${pathname}?${params.toString()}`, { scroll: false });
    },
    [pathname, router, searchParams]
  );

  return (
    <TeamActivityView
      activityWindow={activityWindow}
      onWindowChange={setWindow}
      projectNames={projectNames}
      selectedProjectIds={projectFilters ?? []}
      onSelectAllProjects={clearProjects}
      activity={activity}
      personId={personId}
      onPersonChange={setPersonId}
      currentUserId={me?.user.id}
      inboxes={inboxes}
      presence={presence}
      messages={messages}
    />
  );
}
