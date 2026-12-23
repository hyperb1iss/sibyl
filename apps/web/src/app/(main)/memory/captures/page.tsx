import type { Metadata } from 'next';
import { RawCaptureReview } from '@/components/memory/raw-capture-review';

export const metadata: Metadata = {
  title: 'Raw notes',
};

export default function MemoryCapturesPage() {
  return <RawCaptureReview />;
}
