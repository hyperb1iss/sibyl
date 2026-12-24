import { PRIORITY_ICONS } from '@/components/ui/icons';

/** A mark for work that should go sooner. Every other priority needs none. */
export function PriorityMark({
  priority,
  className = '',
}: {
  priority: string | undefined;
  className?: string;
}) {
  if (priority !== 'critical' && priority !== 'high') return null;
  const Icon = PRIORITY_ICONS[priority];
  return (
    <span
      role="img"
      aria-label={priority}
      title={priority}
      className={`shrink-0 ${priority === 'critical' ? 'text-sc-red' : 'text-sc-fg-primary'} ${className}`}
    >
      <Icon width={20} height={20} strokeWidth={2.3} aria-hidden="true" />
    </span>
  );
}
