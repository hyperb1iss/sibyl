import { entityIcon } from '@/components/ui/entity-icon';
import { Brain, STATUS_ICONS } from '@/components/ui/icons';
import type { DidPart } from './team-format';

function iconFor(kind: string) {
  if (kind === 'done') return STATUS_ICONS.done;
  if (kind === 'memory') return Brain;
  return entityIcon(kind);
}

/** What someone got done, as numbers you can take in at a glance. */
export function DidMarks({
  parts,
  label,
  className = '',
}: {
  parts: DidPart[];
  /** Whose work it is, or from when. */
  label: string;
  className?: string;
}) {
  return (
    <ul aria-label={label} className={`flex flex-wrap gap-x-5 gap-y-1.5 ${className}`}>
      {parts.map(({ kind, count, word }) => {
        const Icon = iconFor(kind);
        return (
          <li key={kind} className="flex items-center gap-2 whitespace-nowrap">
            <Icon
              width={20}
              height={20}
              strokeWidth={2}
              aria-hidden="true"
              className="shrink-0 opacity-75"
            />
            <span>
              <strong className="font-bold">{count.toLocaleString('en-US')}</strong> {word}
            </span>
          </li>
        );
      })}
    </ul>
  );
}
