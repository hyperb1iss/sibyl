'use client';

import Link from 'next/link';
import { RelativeTime } from '@/components/net/net-primitives';
import type { Entity } from '@/lib/api';
import { getEntityFill, getEntityLabel } from '@/lib/constants/entities';

const SHOWN = 6;

/** The newest memories, one row each, led by what kind of thing they are. */
export function Learned({
  memories,
  older,
  total,
  projectNames,
  authorNames,
  onSave,
}: {
  memories: Entity[];
  /** Whether there is more than what these were picked from. */
  older: boolean;
  total: number | undefined;
  projectNames: Map<string, string>;
  authorNames: Map<string, string>;
  onSave: () => void;
}) {
  return (
    <section aria-labelledby="learned-heading" className="mt-16">
      <div className="mb-5 flex flex-wrap items-baseline justify-between gap-x-8 gap-y-1">
        <h2 id="learned-heading" className="text-title">
          what your team learned
        </h2>
        <p className="flex gap-6 text-lg text-sc-fg-muted">
          <button type="button" onClick={onSave} className="underline underline-offset-4">
            save a memory
          </button>
          <Link href="/memory" className="underline underline-offset-4">
            {total === undefined ? 'all of it' : `all ${total.toLocaleString('en-US')}`}
          </Link>
        </p>
      </div>
      {memories.length === 0 ? (
        <p className="bg-sc-bg-elevated px-6 py-8 text-lg text-sc-fg-muted">
          {older
            ? 'Only tasks and projects lately. What was learned before is still there.'
            : 'Nothing saved here yet. Decisions, gotchas and how-tos land here as your agents find them.'}
        </p>
      ) : (
        <ul className="flex flex-col gap-1">
          {memories.slice(0, SHOWN).map(memory => {
            const project = projectNames.get(String(memory.metadata?.project_id ?? ''));
            const author = authorNames.get(String(memory.metadata?.created_by ?? ''));
            const savedAt = memory.created_at ?? memory.updated_at;
            const detail = memory.description || memory.content;
            return (
              <li key={memory.id}>
                <Link
                  href={`/entities/${memory.id}`}
                  className="flex flex-col bg-sc-bg-elevated transition-colors duration-100 hover:bg-sc-bg-surface sm:flex-row"
                >
                  <span
                    className={`shrink-0 px-4.5 py-1.5 text-lg font-bold font-wide sm:w-32 sm:py-4 ${getEntityFill(memory.entity_type)}`}
                  >
                    {getEntityLabel(memory.entity_type)}
                  </span>
                  <span className="flex min-w-0 flex-1 flex-wrap gap-x-8 gap-y-1.5 px-5.5 py-4">
                    <span className="min-w-0 flex-[3_1_20rem]">
                      <span className="block text-xl leading-snug font-semibold font-wide">
                        {memory.name}
                      </span>
                      {detail && detail !== memory.name && (
                        <span className="mt-0.5 line-clamp-2 text-sc-fg-muted">{detail}</span>
                      )}
                    </span>
                    <span className="min-w-0 flex-[1_1_10rem] text-sc-fg-muted">
                      {project && (
                        <span className="block font-semibold text-sc-fg-primary">{project}</span>
                      )}
                      {author && `${author}, `}
                      {savedAt && <RelativeTime iso={savedAt} />}
                    </span>
                  </span>
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
