import type { Metadata } from 'next';
import Link from 'next/link';
import { notFound } from 'next/navigation';
import { SibylLogo } from '@/components/brand/sibyl-logo';
import { ArtifactViewer } from './artifact-viewer';

export const metadata: Metadata = {
  title: 'Artifact | Sibyl',
  robots: { index: false, follow: false, nocache: true },
  referrer: 'no-referrer',
};

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export default async function ArtifactPage({ params }: PageProps<'/a/[artifact_id]/[revision]'>) {
  const { artifact_id: id, revision } = await params;
  if (!UUID.test(id) || !/^[1-9]\d*$/.test(revision) || !Number.isSafeInteger(Number(revision))) {
    notFound();
  }

  return (
    <main className="mx-auto min-h-dvh max-w-4xl px-4 pb-16 sm:px-8">
      <header className="flex items-center gap-4 border-b-4 border-sc-bg-dark py-4">
        <Link href="/" aria-label="Sibyl home" className="rounded">
          <SibylLogo className="h-10" />
        </Link>
        <span className="border-l-4 border-sc-bg-dark pl-4 text-sm text-sc-fg-muted">Artifact</span>
      </header>
      <ArtifactViewer artifactId={id.toLowerCase()} revision={Number(revision)} />
    </main>
  );
}
