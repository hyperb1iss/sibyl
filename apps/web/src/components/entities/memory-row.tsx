import Link from 'next/link';
import { RelativeTime } from '@/components/net/net-primitives';
import type { Entity } from '@/lib/api';
import { entityHref, getEntityFill, getEntityLabel } from '@/lib/constants/entities';
import { descriptionRepeatsContent } from '@/lib/memory-text';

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
  const detail = memory.description || memory.content;
  const repeats = detail === memory.name || descriptionRepeatsContent(detail, memory.name);

  return (
    <Link
      href={entityHref(memory.id, memory.entity_type)}
      className="flex flex-col bg-sc-bg-elevated transition-colors duration-100 hover:bg-sc-bg-surface sm:flex-row"
    >
      <span
        className={`shrink-0 px-5.5 py-1.5 text-lg leading-tight font-bold font-wide break-words sm:w-32 sm:px-4.5 sm:py-4.5 ${getEntityFill(memory.entity_type)}`}
      >
        {getEntityLabel(memory.entity_type)}
      </span>
      <span className="flex min-w-0 flex-1 flex-wrap gap-x-8 gap-y-1.5 px-5.5 py-4">
        <span className="min-w-0 flex-[3_1_20rem]">
          <span className="line-clamp-3 text-xl leading-snug font-semibold font-wide break-words">
            {memory.name}
          </span>
          {detail && !repeats && (
            <span className="mt-0.5 line-clamp-2 break-words text-sc-fg-muted">{detail}</span>
          )}
        </span>
        <span className="min-w-0 flex-[1_1_10rem] text-sc-fg-muted">
          {projectName && (
            <span className="block font-semibold break-words text-sc-fg-primary">
              {projectName}
            </span>
          )}
          {authorName && `${authorName}, `}
          {when && (
            <>
              {changed && 'changed '}
              <RelativeTime iso={when} />
            </>
          )}
        </span>
      </span>
    </Link>
  );
}
