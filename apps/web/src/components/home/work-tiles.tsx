import Link from 'next/link';
import { STATUS_ICONS } from '@/components/ui/icons';
import { TASK_STATUS_CONFIG } from '@/lib/constants/tasks';
import type { OpenWork } from './home-format';

const TILES = [
  { status: 'doing', word: 'moving' },
  { status: 'review', word: 'to review' },
  { status: 'todo', word: 'up next' },
  { status: 'blocked', word: 'waiting' },
] as const;

/** Open work at a glance: an icon, a number and a word for each state. */
export function WorkTiles({ work }: { work: OpenWork }) {
  const shown = TILES.filter(({ status }) => work[status] > 0);
  if (shown.length === 0) return null;
  return (
    <ul aria-label="Open work" className="mt-7 flex flex-wrap gap-1">
      {shown.map(({ status, word }) => {
        const Icon = STATUS_ICONS[status];
        return (
          <li key={status} className="flex-[1_1_7.5rem]">
            <Link
              href="/tasks"
              className={`block px-4 pt-3 pb-3 leading-tight font-bold font-wide transition-colors duration-100 hover:bg-fill-paper ${TASK_STATUS_CONFIG[status].bgClass}`}
            >
              <span className="flex items-center justify-between text-4xl leading-none font-extrabold font-widest">
                {work[status].toLocaleString('en-US')}
                <Icon width={24} height={24} strokeWidth={2.1} aria-hidden="true" />
              </span>
              <span className="mt-1.5 block">{word}</span>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}
