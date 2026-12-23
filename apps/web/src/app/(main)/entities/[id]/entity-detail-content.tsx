'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useMemo } from 'react';
import { MetadataFields } from '@/components/entities/metadata-fields';
import { RelatedEntitiesSection } from '@/components/entities/related-entities-section';
import { usageSentence } from '@/components/entities/usage';
import { useSetBreadcrumb } from '@/components/layout/breadcrumb';
import { ARTICLE_INSET, Disclosure, Facts } from '@/components/memory/disclosure';
import { MemoryArticle } from '@/components/memory/memory-article';
import { usePeople, useProjectNames } from '@/components/memory/use-people';
import { RelativeTime } from '@/components/net/net-primitives';
import type { Entity } from '@/lib/api';
import { formatDateTime } from '@/lib/constants/formatting';
import { useEntity } from '@/lib/hooks';

/** The most connections the server hands over for one memory. */
const ALL_CONNECTIONS = 50;
const NO_CONNECTIONS: NonNullable<Entity['related']> = [];

export function EntityDetailContent({ initialEntity }: { initialEntity: Entity }) {
  const router = useRouter();
  const { data: full } = useEntity(initialEntity.id, undefined, {
    related_limit: ALL_CONNECTIONS,
  });
  const memory = full ?? initialEntity;
  const metadata = memory.metadata ?? {};
  const projectName = useProjectNames().get(String(metadata.project_id ?? ''));
  const authorName = usePeople().get(String(metadata.created_by ?? ''))?.name;

  useSetBreadcrumb([
    { label: 'Home', href: '/' },
    { label: 'Memory', href: '/memory' },
    { label: memory.name, isName: true },
  ]);

  // The connections have a section of their own here, and the project is
  // named at the top of the article.
  const article = useMemo(() => ({ ...memory, related: NO_CONNECTIONS }), [memory]);
  const connected = (memory.related ?? NO_CONNECTIONS).filter(
    ({ id }) => id !== metadata.project_id
  );

  const usage = usageSentence(metadata);
  const lastRecalled =
    typeof metadata.last_recalled_at === 'string' ? metadata.last_recalled_at : null;
  const rawNoteId = typeof metadata.raw_memory_id === 'string' ? metadata.raw_memory_id : null;
  const changed =
    memory.updated_at &&
    memory.created_at &&
    Date.parse(memory.updated_at) - Date.parse(memory.created_at) > 60_000
      ? memory.updated_at
      : null;
  const facts = [
    {
      label: 'used by agents',
      value: usage && (
        <>
          {usage}
          {lastRecalled && (
            <>
              , last <RelativeTime iso={lastRecalled} />
            </>
          )}
        </>
      ),
    },
    { label: 'last changed', value: changed && <RelativeTime iso={changed} /> },
    { label: 'tags', value: memory.tags?.join(', ') },
    {
      label: 'about',
      value: [memory.category, ...(memory.languages ?? [])].filter(Boolean).join(', '),
    },
    { label: 'from the file', value: memory.source_file, mono: true },
    {
      label: 'came from',
      value: rawNoteId && (
        <Link
          href={`/memory/captures?id=${encodeURIComponent(rawNoteId)}`}
          className="underline underline-offset-4 hover:text-sc-fg-primary"
        >
          the raw note
        </Link>
      ),
    },
  ];
  const hasFacts = facts.some(({ value }) => Boolean(value));

  return (
    <MemoryArticle
      memory={article}
      projectName={projectName}
      authorName={authorName}
      onDeleted={() => router.push('/entities')}
    >
      {hasFacts && (
        <div className={`bg-sc-bg-elevated py-6 text-lg ${ARTICLE_INSET}`}>
          <Facts rows={facts} />
        </div>
      )}
      <Disclosure label="details" inset={ARTICLE_INSET}>
        <Facts
          rows={[
            { label: 'ID', value: memory.id, mono: true },
            { label: 'saved', value: memory.created_at && formatDateTime(memory.created_at) },
            { label: 'changed', value: memory.updated_at && formatDateTime(memory.updated_at) },
          ]}
        />
        {Object.keys(metadata).length > 0 && (
          <div className="mt-8">
            <h2 className="mb-3 text-xl font-bold font-wide">metadata</h2>
            <MetadataFields metadata={metadata} />
          </div>
        )}
      </Disclosure>
      <section id="related" className="mt-12 scroll-mt-6">
        {connected.length > 0 ? (
          <RelatedEntitiesSection
            entityId={memory.id}
            entityName={memory.name}
            entityType={memory.entity_type}
            related={connected}
            maxItems={ALL_CONNECTIONS}
            graphLink={connected.length === ALL_CONNECTIONS}
          />
        ) : (
          <>
            <h2 className="mb-4 text-title">connected to</h2>
            <p className="bg-sc-bg-elevated px-5.5 py-6 text-lg text-sc-fg-muted">
              Nothing yet. Links appear as agents save memories that build on this one.
            </p>
          </>
        )}
      </section>
    </MemoryArticle>
  );
}
