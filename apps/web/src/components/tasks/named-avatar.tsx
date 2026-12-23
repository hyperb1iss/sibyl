'use client';

import { PersonAvatar } from '@/components/team/person-avatar';
import { useTeamActivity } from '@/lib/hooks/activity';

/**
 * Whoever goes by this name. Tasks and notes keep names, not user ids, so a
 * teammate is looked up to wear the photo and color they have everywhere else.
 */
export function NamedAvatar({ name, className }: { name: string; className?: string }) {
  const { data } = useTeamActivity({ window: '30d' });
  const person = data?.people.find(member => member.name === name);
  return (
    <PersonAvatar
      name={name}
      seed={person?.user_id}
      avatarUrl={person?.avatar_url}
      className={className}
    />
  );
}
