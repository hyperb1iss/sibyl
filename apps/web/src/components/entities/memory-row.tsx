import Link from 'next/link';
import { RelativeTime } from '@/components/net/net-primitives';
import { KindHex } from '@/components/ui/kind-hex';
import type { Entity } from '@/lib/api';
import { entityHref, getEntityLabel } from '@/lib/constants/entities';

/** One saved thing in a list, led by what kind it is. */
export function MemoryRow({
  memory,
  projectName,
  authorName,
  dated = 'created_at',
}: {
  memory: Entity;
  projectName?: string;
  authorName?: string;
  /** Which date the list is in order of. */
  dated?: 'created_at' | 'updated_at';
}) {
  const savedAt = memory.created_at ?? memory.updated_at;
  const changedAt = dated === 'updated_at' ? memory.updated_at : null;
  const changed = Boolean(
    changedAt && savedAt && Date.parse(changedAt) - Date.parse(savedAt) > 60_000
  );
  const when = changed ? changedAt : savedAt;

  return (
    <Link
      href={entityHref(memory.id, memory.entity_type)}
      className="flex min-h-16 items-center gap-4.5 bg-sc-bg-elevated px-4.5 py-3 -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
    >
      <KindHex type={memory.entity_type} labelled={false} />
      <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-6 gap-y-0.5">
        <span
          title={memory.name}
          className="line-clamp-2 min-w-0 flex-[3_1_18rem] text-lg leading-snug font-semibold font-wide break-words sm:line-clamp-1"
        >
          {memory.name}
        </span>
        <span className="min-w-0 truncate text-sc-fg-muted">
          {getEntityLabel(memory.entity_type)}
          {projectName && ` in ${projectName}`}
          {authorName && `, ${authorName}`}
          {when && (
            <>
              , {changed && 'changed '}
              <RelativeTime iso={when} />
            </>
          )}
        </span>
      </span>
    </Link>
  );
}
