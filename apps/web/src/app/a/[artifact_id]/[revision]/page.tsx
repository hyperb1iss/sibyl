import type { Metadata } from 'next';
import Link from 'next/link';
import { notFound } from 'next/navigation';
import { SibylLogo } from '@/components/brand/sibyl-logo';
import { APP_CONFIG } from '@/lib/constants/app';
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
    <div className="mx-auto min-h-dvh max-w-5xl px-5 pb-20 sm:px-10">
      <header className="flex items-center gap-5 py-7">
        <Link href="/" aria-label="Sibyl home">
          <SibylLogo className="h-10" />
        </Link>
        <p className="font-semibold font-widest text-sc-fg-muted max-sm:leading-tight">
          {APP_CONFIG.TAGLINE}
        </p>
      </header>
      <main>
        <ArtifactViewer artifactId={id.toLowerCase()} revision={Number(revision)} />
      </main>
    </div>
  );
}
