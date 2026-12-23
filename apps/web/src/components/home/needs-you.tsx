import Link from 'next/link';
import type { TaskSummary } from '@/lib/api/work-items';
import { countWord } from './home-format';

const SHOWN = 3;

const STATES = {
  blocked: { fill: 'bg-fill-coral', label: 'blocked' },
  review: { fill: 'bg-fill-yellow', label: 'ready for review' },
} as const;

/** The tasks waiting on a person, as big as they deserve to be. */
export function NeedsYou({
  state,
  tasks,
  count,
  projectNames,
}: {
  state: keyof typeof STATES;
  tasks: TaskSummary[];
  count: number;
  projectNames: Map<string, string>;
}) {
  const { fill, label } = STATES[state];
  return (
    <div className="mt-8 flex flex-col gap-1">
      {tasks.slice(0, SHOWN).map(task => {
        const project = projectNames.get(task.metadata.project_id ?? '');
        return (
          <Link
            key={task.id}
            href={`/tasks/${task.id}`}
            className={`block px-6.5 pt-5 pb-6 text-fill-ink transition-colors duration-100 hover:bg-fill-paper ${fill}`}
          >
            <span className="block font-semibold">
              {label}
              {project && ` in ${project}`}
            </span>
            <span className="mt-1 block text-[1.8rem] leading-[1.12] font-bold font-wide">
              {task.name}
            </span>
            {task.description && task.description !== task.name && (
              <span className="mt-2 line-clamp-3 font-medium">{task.description}</span>
            )}
          </Link>
        );
      })}
      {count > SHOWN && (
        <Link
          href="/tasks"
          className="mt-2 self-start text-lg text-sc-fg-muted underline underline-offset-4"
        >
          and {countWord(count - SHOWN)} more
        </Link>
      )}
    </div>
  );
}
