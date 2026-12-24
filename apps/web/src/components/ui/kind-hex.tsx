import { statusLook } from '@/components/tasks/task-state';
import { type IconComponent, STATUS_ICONS } from '@/components/ui/icons';
import { getEntityFill, getEntityLabel } from '@/lib/constants/entities';
import type { TaskStatusType } from '@/lib/constants/tasks';
import { entityIcon } from './entity-icon';

const SIZES = {
  xs: { hex: 'w-6', icon: 14 },
  sm: { hex: 'w-8', icon: 18 },
  md: { hex: 'w-10', icon: 22 },
} as const;

interface HexIconProps {
  icon: IconComponent;
  /** Classes for the hexagon's solid color and what sits on it. */
  fill: string;
  /** Read out and shown on hover. Leave it out when the word is right beside it. */
  label?: string;
  size?: keyof typeof SIZES;
  className?: string;
}

/** Names what an icon stands for, or hides it where the word is right beside it. */
export function iconName(label: string | undefined) {
  return label ? { role: 'img', 'aria-label': label, title: label } : { 'aria-hidden': true };
}

/** A solid hexagon with an icon on it: what a thing is, before you read its name. */
export function HexIcon({ icon: Icon, fill, label, size = 'md', className = '' }: HexIconProps) {
  const { hex, icon } = SIZES[size];
  return (
    <span
      {...iconName(label)}
      className={`hex flex shrink-0 items-center justify-center self-center ${hex} ${fill} ${className}`}
    >
      <Icon width={icon} height={icon} strokeWidth={2.3} aria-hidden="true" />
    </span>
  );
}

type LookProps = Pick<HexIconProps, 'size' | 'className'> & {
  /**
   * On a block that already has the color, the hexagon turns to ink. `lg` where
   * the block only takes the color on a wide screen.
   */
  onFill?: boolean | 'lg';
  /** Off when the word is right beside it. */
  labelled?: boolean;
};

function inkOn(onFill: boolean | 'lg'): string {
  if (!onFill) return '';
  return onFill === 'lg' ? 'lg:bg-fill-ink! lg:text-fill-paper!' : 'bg-fill-ink! text-fill-paper!';
}

/** What kind of memory something is. */
export function KindHex({
  type,
  onFill = false,
  labelled = true,
  className = '',
  ...rest
}: LookProps & { type: string }) {
  return (
    <HexIcon
      icon={entityIcon(type)}
      fill={getEntityFill(type)}
      label={labelled ? getEntityLabel(type) : undefined}
      className={`${inkOn(onFill)} ${className}`}
      {...rest}
    />
  );
}

/** Where a task stands, or a group of them. */
export function StatusHex({
  status,
  word,
  onFill = false,
  labelled = true,
  className = '',
  ...rest
}: LookProps & {
  status: string;
  /** What to call it, where the status has another name. */
  word?: string;
}) {
  const { label, fill } = statusLook(status);
  return (
    <HexIcon
      icon={STATUS_ICONS[status as TaskStatusType] ?? STATUS_ICONS.backlog}
      fill={fill}
      label={labelled ? (word ?? label) : undefined}
      className={`${inkOn(onFill)} ${className}`}
      {...rest}
    />
  );
}
