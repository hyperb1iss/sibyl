import Link from 'next/link';
import { StatusStrip } from '@/components/tasks/status-bar';
import { EPIC_LOOK, type EpicItem, progressWords } from './epic-state';

function Row({ item, projectName }: { item: EpicItem; projectName?: string }) {
  const { epic, counts, total, status } = item;
  const { label, fill } = EPIC_LOOK[status];
  const { priority } = epic.metadata;
  const urgent = status !== 'completed' && (priority === 'critical' || priority === 'high');

  return (
    <Link
      href={`/epics/${epic.id}`}
      className="flex flex-col bg-sc-bg-elevated -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface sm:flex-row"
    >
      <span
        className={`flex shrink-0 items-center px-4.5 py-1.5 text-lg font-bold font-wide sm:w-32 ${fill}`}
      >
        {label}
      </span>
      <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-10 gap-y-3 px-5.5 py-4">
        <span className="min-w-0 flex-[3_1_18rem]">
          <span className="block text-2xl leading-tight font-bold font-wide break-words">
            {epic.name}
          </span>
          {epic.description && epic.description !== epic.name && (
            <span className="mt-1 line-clamp-2 text-sc-fg-muted">{epic.description}</span>
          )}
        </span>
        <span className="min-w-0 flex-[1_1_12rem]">
          <span className="block font-semibold">
            {projectName}
            {urgent && (
              <span className={priority === 'critical' ? 'text-sc-red' : ''}>
                {projectName ? ', ' : ''}
                {priority}
              </span>
            )}
          </span>
          <span className="block text-sc-fg-muted">{progressWords(item)}</span>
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
