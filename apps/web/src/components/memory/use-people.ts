'use client';

import { useMemo } from 'react';
import type { TeamActivityPerson } from '@/lib/api/activity';
import { useProjects } from '@/lib/hooks';
import { useTeamActivity } from '@/lib/hooks/activity';

/** Everyone here by user id, for putting names to who saved or read something. */
export function usePeople(projectIds?: string[]): Map<string, TeamActivityPerson> {
  const { data } = useTeamActivity({ window: '30d', projectIds });
  return useMemo(
    () => new Map((data?.people ?? []).map(person => [person.user_id, person])),
    [data]
  );
}

/** Project names by id, archived ones left out. */
export function useProjectNames(): Map<string, string> {
  const { data } = useProjects();
  return useMemo(
    () => new Map((data?.entities ?? []).map(project => [project.id, project.name])),
    [data]
  );
}
