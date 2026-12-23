import type { Metadata } from 'next';
import { Suspense } from 'react';

import { TeamSkeleton } from '@/components/team';
import { TeamContent } from './team-content';

export const metadata: Metadata = {
  title: 'Team',
  description: 'Your team, their agents, and what they have been doing',
};

export default function TeamPage() {
  return (
    <Suspense fallback={<TeamSkeleton />}>
      <TeamContent />
    </Suspense>
  );
}
