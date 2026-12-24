'use client';

import Link from 'next/link';
import { memo, useMemo, useState } from 'react';
import { RelativeTime } from '@/components/net/net-primitives';
import { X } from '@/components/ui/icons';
import { KindHex } from '@/components/ui/kind-hex';
import { Markdown } from '@/components/ui/markdown';
import type { RelatedEntitySummary } from '@/lib/api/graph';
import { entityHref, getEntityFill, getEntityLabel } from '@/lib/constants/entities';
import { useEntity } from '@/lib/hooks/graph';
import { memoryText } from '@/lib/memory-text';

const FIRST = 6;

/** What the panel needs to know of something this memory is connected to. */
export type Connected = Pick<RelatedEntitySummary, 'id' | 'name' | 'entity_type'>;

interface EntityDetailPanelProps {
  entityId: string;
  onClose: () => void;
  /** Opens a connected memory in place. Without it, connections lead to their pages. */
  onSelect?: (entityId: string) => void;
  variant?: 'sidebar' | 'sheet';
  queryMode?: 'default' | 'graph';
  relatedEntities?: Connected[] | null;
}

/** One of each, with kinds taking turns, so the first few show the range. */
function mixKinds(entities: Connected[]): Connected[] {
  const byKind = new Map<string, Connected[]>();
  const seen = new Set<string>();
  for (const entity of entities) {
    if (seen.has(entity.id)) continue;
    seen.add(entity.id);
    const kind = byKind.get(entity.entity_type) ?? [];
    kind.push(entity);
    byKind.set(entity.entity_type, kind);
  }
  const kinds = [...byKind.values()].sort((a, b) => b.length - a.length);
  const mixed: Connected[] = [];
  for (let turn = 0; mixed.length < seen.size; turn++) {
    for (const kind of kinds) {
      if (kind[turn]) mixed.push(kind[turn]);
    }
  }
  return mixed;
}

function Connection({ entity, onSelect }: { entity: Connected; onSelect?: (id: string) => void }) {
  const className =
    'flex min-h-13 w-full items-center gap-3.5 bg-sc-bg-elevated px-5 py-2.5 text-left font-semibold leading-tight -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface';
  const content = (
    <>
      <KindHex type={entity.entity_type} size="sm" labelled={false} />
      <span className="line-clamp-2 min-w-0 break-words">
        {entity.name}
        <span className="sr-only">, {getEntityLabel(entity.entity_type)}</span>
      </span>
    </>
  );
  return onSelect ? (
    <button type="button" onClick={() => onSelect(entity.id)} className={className}>
      {content}
    </button>
  ) : (
    <Link href={entityHref(entity.id, entity.entity_type)} className={className}>
      {content}
    </Link>
  );
}

/** The memory picked on the map, large on its own color, over what it connects to. */
export const EntityDetailPanel = memo(function EntityDetailPanel({
  entityId,
  onClose,
  onSelect,
  variant = 'sidebar',
  queryMode = 'default',
  relatedEntities,
}: EntityDetailPanelProps) {
  const {
    data: entity,
    isLoading,
    error,
  } = useEntity(
    entityId,
    undefined,
    queryMode === 'graph' ? { include_summary: false, related_limit: 0 } : undefined
  );
  const [showAll, setShowAll] = useState(false);
  const connected = useMemo(
    () => mixKinds(relatedEntities ?? entity?.related ?? []),
    [relatedEntities, entity?.related]
  );

  const { lead, body } = entity ? memoryText(entity) : { lead: null, body: null };
  const learnings =
    typeof entity?.metadata?.learnings === 'string' ? entity.metadata.learnings : null;
  const savedAt = entity?.created_at ?? entity?.updated_at;
  const kind = entity?.entity_type ?? '';

  const close = (
    <button
      type="button"
      onClick={onClose}
      aria-label={variant === 'sheet' ? 'Close' : 'Close panel'}
      className="-mt-2 -mr-3 ml-auto flex size-11 shrink-0 items-center justify-center"
    >
      <X width={22} height={22} />
    </button>
  );

  return (
    <article
      className={`flex flex-col gap-1 overflow-y-auto ${
        variant === 'sheet' ? 'max-h-[56dvh]' : 'h-full w-[min(26rem,36vw)]'
      }`}
    >
      {!entity ? (
        <div className="flex min-h-48 bg-sc-bg-elevated p-6 text-lg">
          <p className={isLoading ? 'text-sc-fg-muted' : 'font-semibold'}>
            {error || !isLoading ? "That memory isn't here any more." : 'opening it…'}
          </p>
          {close}
        </div>
      ) : (
        <>
          <div className={`flex shrink-0 flex-col gap-4 px-6 pt-5 pb-6 ${getEntityFill(kind)}`}>
            <div className="flex items-start">
              <p className="text-lg font-semibold">
                {getEntityLabel(kind)}
                {savedAt && (
                  <span className="font-normal">
                    {', saved '}
                    <RelativeTime iso={savedAt} />
                  </span>
                )}
              </p>
              {close}
            </div>
            <h2 className="line-clamp-6 text-[clamp(1.75rem,2.5vw,2.375rem)] leading-none font-extrabold font-widest break-words">
              {entity.name}
            </h2>
            {lead && lead !== entity.name && (
              <p className="text-xl leading-snug font-medium break-words">{lead}</p>
            )}
            <Link
              href={entityHref(entity.id, kind)}
              className="mt-2 inline-flex min-h-12 items-center self-start bg-fill-ink px-5.5 text-lg font-semibold text-fill-paper transition-colors duration-100 hover:bg-fill-slate"
            >
              open it
            </Link>
          </div>

          {connected.length > 0 && (
            <section aria-label="Connected to" className="flex shrink-0 flex-col gap-1">
              <h3 className="px-6 pt-4 pb-2 text-xl">connected to {connected.length}</h3>
              {connected.slice(0, showAll ? undefined : FIRST).map(item => (
                <Connection key={item.id} entity={item} {...(onSelect ? { onSelect } : {})} />
              ))}
              {connected.length > FIRST && !showAll && (
                <button
                  type="button"
                  onClick={() => setShowAll(true)}
                  className="min-h-13 bg-sc-bg-elevated px-6 text-left font-semibold underline underline-offset-4 -outline-offset-3 hover:bg-sc-bg-surface"
                >
                  show the other {connected.length - FIRST}
                </button>
              )}
            </section>
          )}

          {[body, learnings].map(
            (text, index) =>
              text && (
                <div key={index} className="shrink-0 bg-sc-bg-elevated px-6 py-6">
                  {index === 1 && <h3 className="mb-3 text-xl">what we learned</h3>}
                  <Markdown content={text} />
                </div>
              )
          )}
        </>
      )}
    </article>
  );
});
