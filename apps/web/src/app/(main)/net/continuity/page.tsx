import type { Metadata } from 'next';
import { Suspense } from 'react';
import { ContinuityContent } from './continuity-content';
import { ContinuityFrame, ContinuityLoading } from './continuity-frame';

export const metadata: Metadata = { title: 'Handoffs' };

export default function ContinuityPage() {
  return (
    <Suspense
      fallback={
        <ContinuityFrame>
          <ContinuityLoading />
        </ContinuityFrame>
      }
    >
      <ContinuityContent />
    </Suspense>
  );
}
