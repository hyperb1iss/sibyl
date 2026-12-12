import type { Metadata } from 'next';
import { Suspense } from 'react';
import { ContinuityContent, ContinuityLoading } from './continuity-content';

export const metadata: Metadata = { title: 'Continuity' };

export default function ContinuityPage() {
  return (
    <Suspense fallback={<ContinuityLoading />}>
      <ContinuityContent />
    </Suspense>
  );
}
