import type { Metadata } from 'next';
import Link from 'next/link';
import { notFound } from 'next/navigation';
import { Suspense } from 'react';
import { MemoryPageSkeleton } from '@/components/entities/memory-page-skeleton';
import { ErrorState } from '@/components/ui/empty-state';
import { failureReason } from '@/lib/api/failure-reason';
import { fetchEntity } from '@/lib/api-server';
import { getEntityLabel } from '@/lib/constants/entities';
import { EntityDetailContent } from './entity-detail-content';

interface PageProps {
  params: Promise<{ id: string }>;
}

export async function generateMetadata({ params }: PageProps): Promise<Metadata> {
  const { id } = await params;
  try {
    const entity = await fetchEntity(id);
    return {
      title: entity.name,
      description: entity.description || `A ${getEntityLabel(entity.entity_type)} in Sibyl`,
    };
  } catch {
    return { title: 'Memory' };
  }
}

export default async function EntityDetailPage({ params }: PageProps) {
  const { id } = await params;

  try {
    const entity = await fetchEntity(id);

    return (
      <Suspense fallback={<MemoryPageSkeleton />}>
        <EntityDetailContent initialEntity={entity} />
      </Suspense>
    );
  } catch (error) {
    if (error instanceof Error && error.message.includes('404')) {
      notFound();
    }

    return (
      <ErrorState
        title="Couldn't open this memory"
        message={failureReason(error)}
        action={
          <Link
            href="/entities"
            className="inline-flex min-h-11 items-center bg-sc-bg-highlight px-4.5 font-semibold font-wide hover:bg-sc-bg-surface"
          >
            browse memories
          </Link>
        }
      />
    );
  }
}
