'use client';

import Link from 'next/link';
import { RelativeTime } from '@/components/net/net-primitives';
import { Plus } from '@/components/ui/icons';
import { KindHex } from '@/components/ui/kind-hex';
import type { Entity } from '@/lib/api';
import { getEntityLabel } from '@/lib/constants/entities';

const SHOWN = 6;

/** The newest memories, one line each, led by what kind of thing they are. */
export function Learned({
  memories,
  older,
  total,
  projectNames,
  onSave,
}: {
  memories: Entity[];
  /** Whether there is more than what these were picked from. */
  older: boolean;
  total: number | undefined;
  projectNames: Map<string, string>;
  onSave: () => void;
}) {
  return (
    <section aria-labelledby="learned-heading" className="mt-14">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-x-8 gap-y-1">
        <h2 id="learned-heading" className="text-title">
          what your team learned
        </h2>
        <p className="flex items-center gap-6 text-lg text-sc-fg-muted">
          <button
            type="button"
            onClick={onSave}
            className="flex min-h-11 items-center gap-1.5 hover:text-sc-fg-primary"
          >
            <Plus width={20} height={20} strokeWidth={2} aria-hidden="true" />
            save a memory
          </button>
          <Link
            href="/memory"
            className="flex min-h-11 items-center underline underline-offset-4 hover:text-sc-fg-primary"
          >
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
            const savedAt = memory.created_at ?? memory.updated_at;
            return (
              <li key={memory.id}>
                <Link
                  href={`/entities/${memory.id}`}
                  className="flex min-h-15 items-center gap-4.5 bg-sc-bg-elevated px-4.5 py-2.5 -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
                >
                  <KindHex type={memory.entity_type} labelled={false} />
                  <span className="min-w-0 flex-1 sm:flex sm:items-baseline sm:gap-6">
                    <span
                      title={memory.name}
                      className="line-clamp-2 min-w-0 flex-1 text-lg leading-snug font-semibold font-wide break-words sm:line-clamp-1"
                    >
                      {memory.name}
                    </span>
                    <span className="flex shrink-0 text-sc-fg-muted sm:max-w-[max(35%,15rem)]">
                      <span className="truncate">
                        {getEntityLabel(memory.entity_type)}
                        {project && ` in ${project}`}
                      </span>
                      {savedAt && (
                        <span className="shrink-0">
                          , <RelativeTime iso={savedAt} />
                        </span>
                      )}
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
