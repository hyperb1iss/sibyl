'use client';

import { useSetBreadcrumb } from '@/components/layout/breadcrumb';
import { SynthesisRunner } from '@/components/memory/synthesis-runner';

export default function MemorySynthesizePage() {
  useSetBreadcrumb([
    { label: 'Home', href: '/' },
    { label: 'Memory', href: '/memory' },
    { label: 'Write a document' },
  ]);

  return <SynthesisRunner />;
}
