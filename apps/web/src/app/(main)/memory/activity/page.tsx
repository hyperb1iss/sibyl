import type { Metadata } from 'next';
import { Suspense } from 'react';

import { ActivitySkeleton } from '@/components/memory/activity-skeleton';
import { MemoryActivityContent } from './activity-content';

export const metadata: Metadata = {
  title: 'Memory activity',
  description: 'What came in, who read it and what changed',
};

export default function MemoryActivityPage() {
  return (
    <Suspense fallback={<ActivitySkeleton />}>
      <MemoryActivityContent />
    </Suspense>
  );
}
