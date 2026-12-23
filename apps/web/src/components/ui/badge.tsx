'use client';

import { AnimatePresence, motion } from 'motion/react';
import { Check, RefreshDouble, Xmark } from '@/components/ui/icons';
import { getEntityFill } from '@/lib/constants/entities';
import { getRelationshipConfig } from '@/lib/constants/relationships';
import { EntityIcon } from './entity-icon';

type BadgeSize = 'sm' | 'md' | 'lg';

const sizes: Record<BadgeSize, { classes: string; iconSize: number }> = {
  sm: { classes: 'px-2 py-0.5 text-xs gap-1', iconSize: 12 },
  md: { classes: 'px-2.5 py-1 text-sm gap-1.5', iconSize: 14 },
  lg: { classes: 'px-3 py-1.5 text-sm gap-2', iconSize: 16 },
};

// A kind of memory, as a solid block in its color
interface EntityBadgeProps {
  type: string;
  size?: BadgeSize;
  showIcon?: boolean;
  className?: string;
}

export function EntityBadge({
  type,
  size = 'sm',
  showIcon = false,
  className = '',
}: EntityBadgeProps) {
  const sizeConfig = sizes[size];

  return (
    <span
      className={`inline-flex items-center font-semibold font-wide lowercase ${sizeConfig.classes} ${getEntityFill(type)} ${className}`}
    >
      {showIcon && <EntityIcon type={type} size={sizeConfig.iconSize} />}
      {type.replace(/_/g, ' ')}
    </span>
  );
}

// Relationship label with a chip of its color
interface RelationshipBadgeProps {
  type: string;
  direction?: 'outgoing' | 'incoming';
  size?: 'xs';
  className?: string;
}

const relationshipBadgeSizes = {
  xs: 'px-2 py-0.5 text-xs',
} as const;

export function RelationshipBadge({
  type,
  direction,
  size = 'xs',
  className = '',
}: RelationshipBadgeProps) {
  const config = getRelationshipConfig(type);
  const sizeClasses = relationshipBadgeSizes[size];

  return (
    <span
      className={`inline-flex items-center gap-1.5 bg-sc-bg-highlight font-medium text-sc-fg-secondary ${sizeClasses} ${className}`}
      title={`${direction === 'incoming' ? '← ' : '→ '}${config.label}`}
    >
      <span aria-hidden="true" className="size-2" style={{ backgroundColor: config.color }} />
      {direction === 'incoming' && <span>←</span>}
      {config.label}
      {direction === 'outgoing' && <span>→</span>}
    </span>
  );
}

// Status indicator badges
type StatusType = 'healthy' | 'unhealthy' | 'warning' | 'idle' | 'running' | 'unknown';
type StatusValue = StatusType | boolean;

interface StatusBadgeProps {
  status: StatusValue;
  label?: string;
  pulse?: boolean;
  variant?: 'dot' | 'chip';
}

const statusStyles: Record<StatusType, { chip: string; dot: string; icon: React.ReactNode }> = {
  healthy: {
    chip: 'bg-fill-green text-fill-ink',
    dot: 'bg-sc-green',
    icon: <Check width={14} height={14} />,
  },
  unhealthy: {
    chip: 'bg-fill-red text-fill-ink',
    dot: 'bg-sc-red',
    icon: <Xmark width={14} height={14} />,
  },
  warning: {
    chip: 'bg-fill-yellow text-fill-ink',
    dot: 'bg-sc-yellow',
    icon: <RefreshDouble width={14} height={14} />,
  },
  idle: {
    chip: 'bg-fill-green text-fill-ink',
    dot: 'bg-sc-green',
    icon: <RefreshDouble width={14} height={14} />,
  },
  running: {
    chip: 'bg-fill-cyan text-fill-ink',
    dot: 'bg-sc-cyan',
    icon: <RefreshDouble width={14} height={14} />,
  },
  unknown: {
    chip: 'bg-sc-bg-highlight text-sc-fg-muted',
    dot: 'bg-sc-fg-subtle',
    icon: <RefreshDouble width={14} height={14} />,
  },
};

function resolveStatus(status: StatusValue): StatusType {
  if (status === true || status === 'healthy') {
    return 'healthy';
  }

  if (status === false || status === 'unhealthy') {
    return 'unhealthy';
  }

  if (status === 'warning' || status === 'idle' || status === 'running' || status === 'unknown') {
    return status;
  }

  return 'unknown';
}

function formatStatusLabel(status: StatusType): string {
  return status.charAt(0).toUpperCase() + status.slice(1);
}

export function StatusBadge({ status, label, pulse = false, variant = 'dot' }: StatusBadgeProps) {
  const resolvedStatus = resolveStatus(status);
  const style = statusStyles[resolvedStatus];
  const displayLabel = label ?? formatStatusLabel(resolvedStatus);

  if (variant === 'chip') {
    return (
      <span
        className={`inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-semibold ${style.chip}`}
      >
        <span className={pulse ? 'animate-pulse' : ''}>{style.icon}</span>
        <span>{displayLabel}</span>
      </span>
    );
  }

  return (
    <span className="inline-flex items-center gap-2 text-sm font-medium text-sc-fg-primary">
      <span className={`size-2.5 rounded-full ${style.dot} ${pulse ? 'animate-pulse' : ''}`} />
      {displayLabel}
    </span>
  );
}

// Removable badge with dismiss button
type BadgeColor = 'purple' | 'cyan' | 'coral' | 'yellow' | 'green' | 'red' | 'gray';

interface RemovableBadgeProps {
  children: React.ReactNode;
  onRemove: () => void;
  color?: BadgeColor;
  size?: BadgeSize;
  disabled?: boolean;
}

const badgeColors: Record<BadgeColor, string> = {
  purple: 'bg-fill-magenta text-fill-ink',
  cyan: 'bg-fill-cyan text-fill-ink',
  coral: 'bg-fill-coral text-fill-ink',
  yellow: 'bg-fill-yellow text-fill-ink',
  green: 'bg-fill-green text-fill-ink',
  red: 'bg-fill-red text-fill-ink',
  gray: 'bg-sc-bg-highlight text-sc-fg-primary',
};

export function RemovableBadge({
  children,
  onRemove,
  color = 'gray',
  size = 'md',
  disabled = false,
}: RemovableBadgeProps) {
  const sizeConfig = sizes[size];

  return (
    <motion.span
      initial={{ opacity: 0, scale: 0.8 }}
      animate={{ opacity: 1, scale: 1 }}
      exit={{ opacity: 0, scale: 0.8 }}
      transition={{ duration: 0.15 }}
      className={`inline-flex items-center font-medium ${sizeConfig.classes} ${badgeColors[color]} ${disabled ? 'opacity-50' : ''}`}
    >
      <span className="truncate max-w-[200px]">{children}</span>
      <button
        type="button"
        onClick={onRemove}
        disabled={disabled}
        className="-mr-1 ml-1 p-0.5 hover:bg-fill-ink hover:text-fill-paper disabled:cursor-not-allowed disabled:opacity-50"
        aria-label="Remove"
      >
        <Xmark className="w-3 h-3" />
      </button>
    </motion.span>
  );
}

// Wrapper component for animated badge lists
interface BadgeListProps {
  children: React.ReactNode;
  className?: string;
}

export function BadgeList({ children, className = '' }: BadgeListProps) {
  return (
    <div className={`flex flex-wrap gap-2 ${className}`}>
      <AnimatePresence mode="popLayout">{children}</AnimatePresence>
    </div>
  );
}
