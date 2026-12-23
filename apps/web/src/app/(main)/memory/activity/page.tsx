import type { Metadata } from 'next';
import { Suspense } from 'react';

import { MemoryHomeSkeleton } from '@/components/suspense-boundary';
import { MemoryActivityContent } from './activity-content';

export const metadata: Metadata = {
  title: 'Memory activity',
  description: 'What came in, who recalled it, and which agents can read it',
};

export default function MemoryActivityPage() {
  return (
    <Suspense fallback={<MemoryHomeSkeleton />}>
      <MemoryActivityContent />
    </Suspense>
  );
}
