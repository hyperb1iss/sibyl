'use client';

import { use } from 'react';
import { SourceInspectPanel } from '@/components/memory/source-inspect-panel';

export default function MemorySourcePage({ params }: { params: Promise<{ sourceId: string }> }) {
  const { sourceId } = use(params);
  return <SourceInspectPanel sourceId={decodeURIComponent(sourceId)} />;
}
