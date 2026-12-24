import Link from 'next/link';
import { StatusHex } from '@/components/ui/kind-hex';
import type { TaskSummary } from '@/lib/api/work-items';

/** A task on one line: where it stands, its name, and the project it is in. */
export function TaskLine({ task, projectName }: { task: TaskSummary; projectName?: string }) {
  return (
    <Link
      href={`/tasks/${task.id}`}
      className="flex min-h-14 items-center gap-4 bg-sc-bg-elevated px-4 py-2 -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
    >
      <StatusHex status={String(task.metadata.status ?? 'todo')} size="sm" />
      <span
        title={task.name}
        className="line-clamp-2 min-w-0 flex-1 text-lg leading-snug font-semibold break-words sm:line-clamp-1"
      >
        {task.name}
      </span>
      {projectName && (
        <span className="max-w-[35%] shrink-0 truncate text-sc-fg-muted max-sm:hidden">
          {projectName}
        </span>
      )}
    </Link>
  );
}
