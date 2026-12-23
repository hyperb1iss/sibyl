import type { Metadata } from 'next';

export const metadata: Metadata = {
  title: 'Sources',
  description: 'The docs sites and folders Sibyl reads for your team',
};

export default function SourcesLayout({ children }: { children: React.ReactNode }) {
  return children;
}
