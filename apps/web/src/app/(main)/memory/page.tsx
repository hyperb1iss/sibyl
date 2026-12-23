import type { Metadata } from 'next';
import { Suspense } from 'react';

import { MemoryReader } from '@/components/memory/memory-reader';
import { MemoryReaderSkeleton } from '@/components/memory/memory-reader-skeleton';

export const metadata: Metadata = {
  title: 'Memory',
  description: 'Everything your team and its agents have learned, newest first',
};

export default function MemoryPage() {
  return (
    <Suspense fallback={<MemoryReaderSkeleton />}>
      <MemoryReader />
    </Suspense>
  );
}
