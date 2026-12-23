import type { EpicStatus } from '@/lib/api/work-items';
import { EPIC_LOOK, EPIC_STATUSES, type EpicItem } from './epic-state';

/** How many epics are in each state. Press one to see only those. */
export function EpicFilter({
  items,
  picked,
  onToggle,
}: {
  items: EpicItem[];
  picked: Set<EpicStatus>;
  onToggle: (status: EpicStatus) => void;
}) {
  // With everything in one state the headline has said it already.
  if (picked.size === 0 && new Set(items.map(item => item.status)).size < 2) return null;

  return (
    <fieldset className="mb-6 flex flex-wrap gap-1">
      <legend className="sr-only">Show only epics that are</legend>
      {EPIC_STATUSES.map(status => {
        const count = items.filter(item => item.status === status).length;
        const on = picked.has(status);
        if (count === 0 && !on) return null;
        const { label, fill } = EPIC_LOOK[status];
        return (
          <button
            key={status}
            type="button"
            aria-pressed={on}
            onClick={() => onToggle(status)}
            className={`px-4 pt-3 pb-3.5 text-left leading-tight font-bold font-wide transition-colors duration-100 ${
              on || picked.size === 0
                ? `${fill} ${on ? '' : 'hover:bg-fill-paper hover:text-fill-ink'}`
                : 'bg-sc-bg-elevated hover:bg-sc-bg-surface'
            }`}
            style={{ flex: `${Math.max(count, 1)} 1 6.75rem` }}
          >
            <span className="block text-4xl leading-none font-extrabold font-widest">{count}</span>
            {label}
          </button>
        );
      })}
    </fieldset>
  );
}
