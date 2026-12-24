import Link from 'next/link';
import { PriorityMark } from '@/components/tasks/priority-mark';
import { StatusStrip } from '@/components/tasks/status-bar';
import { StatusHex } from '@/components/ui/kind-hex';
import { EPIC_LOOK, type EpicItem, progressWords } from './epic-state';

function Row({ item, projectName }: { item: EpicItem; projectName?: string }) {
  const { epic, counts, total, status } = item;
  const { label, status: look } = EPIC_LOOK[status];
  const { priority } = epic.metadata;
  const urgent = status !== 'completed' && (priority === 'critical' || priority === 'high');

  return (
    <Link
      href={`/epics/${epic.id}`}
      className="flex items-center gap-4.5 bg-sc-bg-elevated px-4.5 py-4 -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
    >
      {/* A finished one reads "all three done" already. */}
      <StatusHex status={look} word={label} labelled={status !== 'completed' || total === 0} />
      <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-10 gap-y-3">
        <span className="min-w-0 flex-[3_1_18rem]">
          <span
            title={epic.name}
            className="line-clamp-2 text-xl leading-tight font-bold font-wide break-words"
          >
            {epic.name}
          </span>
          {epic.description && epic.description !== epic.name && (
            <span className="mt-0.5 line-clamp-1 text-sc-fg-muted">{epic.description}</span>
          )}
        </span>
        <span className="min-w-0 flex-[1_1_12rem]">
          <span className="flex items-center gap-2">
            <span className="min-w-0 truncate text-sc-fg-muted">
              {projectName && <span className="text-sc-fg-primary">{projectName}, </span>}
              {progressWords(item)}
            </span>
            {urgent && <PriorityMark priority={priority} />}
          </span>
          {total > 0 && <StatusStrip counts={counts} className="mt-2" />}
        </span>
      </span>
    </Link>
  );
}

/** Epics one under the other, each led by where it stands. */
export function EpicList({
  items,
  projectNames,
}: {
  items: EpicItem[];
  projectNames: Map<string, string>;
}) {
  return (
    <ul className="flex flex-col gap-1">
      {items.map(item => (
        <li key={item.epic.id}>
          <Row item={item} projectName={projectNames.get(item.epic.metadata.project_id ?? '')} />
        </li>
      ))}
    </ul>
  );
}
