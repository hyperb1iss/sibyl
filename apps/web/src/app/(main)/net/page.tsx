import type { Metadata } from 'next';
import { Suspense } from 'react';
import { NetSkeleton } from '@/components/net';
import { NetContent } from './net-content';

export const metadata: Metadata = {
  title: 'Messages',
  description: "What your team's agents are saying to each other",
};

export default function NetPage() {
  return (
    <Suspense fallback={<NetSkeleton />}>
      <NetContent />
    </Suspense>
  );
}
