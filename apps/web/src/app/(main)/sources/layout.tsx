import type { Metadata } from 'next';

export const metadata: Metadata = {
  title: 'Sources',
  description: 'The documentation Sibyl has read for your team',
};

export default function SourcesLayout({ children }: { children: React.ReactNode }) {
  return children;
}
