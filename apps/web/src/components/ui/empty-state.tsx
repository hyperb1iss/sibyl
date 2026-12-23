'use client';

import Link from 'next/link';
import type { ReactNode } from 'react';
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  Cube,
  Flash,
  List,
  PlusCircle,
  Search,
  WifiOff,
} from '@/components/ui/icons';

interface EmptyStateAction {
  label: string;
  onClick?: () => void;
  href?: string;
  variant?: 'primary' | 'secondary';
}

interface EnhancedEmptyStateProps {
  icon: React.ReactNode;
  title: string;
  description: string;
  actions?: EmptyStateAction[];
  variant?: 'default' | 'success' | 'filtered';
}

const EMPTY_FILL = {
  default: 'bg-fill-violet text-fill-ink',
  success: 'bg-fill-green text-fill-ink',
  filtered: 'bg-fill-yellow text-fill-ink',
};

export function EnhancedEmptyState({
  icon,
  title,
  description,
  actions,
  variant = 'default',
}: EnhancedEmptyStateProps) {
  return (
    <div className="flex animate-fade-in flex-col items-start gap-3 bg-sc-bg-elevated px-6 py-10 sm:px-10 sm:py-14">
      <span
        aria-hidden="true"
        className={`hex mb-3 flex w-18 items-center justify-center ${EMPTY_FILL[variant]}`}
      >
        {icon}
      </span>
      <h3 className="text-2xl font-extrabold font-widest sm:text-3xl">{title}</h3>
      <p className="max-w-lg text-lg text-sc-fg-muted">{description}</p>

      {actions && actions.length > 0 && (
        <div className="mt-4 flex flex-wrap gap-1">
          {actions.map(action => {
            const className = `inline-flex min-h-11 items-center px-4.5 font-semibold font-wide transition-colors duration-100 ${
              action.variant === 'secondary'
                ? 'bg-sc-bg-highlight text-sc-fg-primary hover:bg-sc-bg-surface'
                : 'bg-fill-magenta text-fill-ink hover:bg-fill-magenta-bright'
            }`;

            if (action.href) {
              return (
                <Link key={action.label} href={action.href} className={className}>
                  {action.label}
                </Link>
              );
            }

            return (
              <button
                key={action.label}
                type="button"
                onClick={action.onClick}
                className={className}
              >
                {action.label}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

// Pre-built empty states for common scenarios
export function TasksEmptyState({ onCreateTask }: { onCreateTask?: () => void }) {
  return (
    <EnhancedEmptyState
      icon={<List width={30} height={30} />}
      title="nothing matches"
      description="No task fits these filters. Loosen one, or press C to add a task."
      actions={[
        ...(onCreateTask ? [{ label: 'add a task', onClick: onCreateTask }] : []),
        { label: 'see projects', href: '/projects', variant: 'secondary' },
      ]}
    />
  );
}

// Basic empty state for when there's no data.
interface EmptyStateProps {
  icon?: ReactNode;
  title: string;
  description?: string;
  action?: ReactNode;
  variant?: 'default' | 'search' | 'data' | 'create';
}

const EMPTY_STATE_ICONS = {
  search: <Search width={30} height={30} />,
  data: <BarChart3 width={30} height={30} />,
  create: <PlusCircle width={30} height={30} />,
  default: <Cube width={30} height={30} />,
};

export function EmptyState({
  icon,
  title,
  description,
  action,
  variant = 'default',
}: EmptyStateProps) {
  return (
    <div className="flex animate-fade-in flex-col items-center gap-2 py-14 text-center">
      <span
        aria-hidden="true"
        className="hex mb-3 flex w-16 items-center justify-center bg-sc-bg-surface text-sc-fg-primary"
      >
        {icon ?? EMPTY_STATE_ICONS[variant]}
      </span>
      <p className="text-xl font-bold font-wide text-sc-fg-primary">{title}</p>
      {description && <p className="max-w-md text-sc-fg-muted">{description}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

// Error state component - friendly and helpful
interface ErrorStateProps {
  title?: string;
  message: string;
  action?: ReactNode;
  variant?: 'error' | 'warning' | 'offline';
}

const ERROR_VARIANTS = {
  error: {
    icon: <AlertTriangle width={30} height={30} />,
    title: "that didn't work",
    fill: 'bg-fill-red text-fill-ink',
  },
  warning: {
    icon: <Flash width={30} height={30} />,
    title: 'heads up',
    fill: 'bg-fill-yellow text-fill-ink',
  },
  offline: {
    icon: <WifiOff width={30} height={30} />,
    title: 'connection lost',
    fill: 'bg-fill-coral text-fill-ink',
  },
};

export function ErrorState({ title, message, action, variant = 'error' }: ErrorStateProps) {
  const variantConfig = ERROR_VARIANTS[variant];

  return (
    <div className="flex animate-fade-in flex-col items-center gap-2 py-12 text-center">
      <span
        aria-hidden="true"
        className={`hex mb-3 flex w-16 items-center justify-center ${variantConfig.fill}`}
      >
        {variantConfig.icon}
      </span>
      <p className="text-xl font-bold font-wide text-sc-fg-primary">
        {title ?? variantConfig.title}
      </p>
      <p className="max-w-md text-sc-fg-muted">{message}</p>
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

interface SuccessStateProps {
  title: string;
  message?: string;
  action?: ReactNode;
}

export function SuccessState({ title, message, action }: SuccessStateProps) {
  return (
    <div className="flex animate-fade-in flex-col items-center gap-2 py-12 text-center">
      <span
        aria-hidden="true"
        className="hex mb-3 flex w-16 items-center justify-center bg-fill-green text-fill-ink"
      >
        <CheckCircle2 width={30} height={30} />
      </span>
      <p className="text-xl font-bold font-wide text-sc-fg-primary">{title}</p>
      {message && <p className="max-w-md text-sc-fg-muted">{message}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}
