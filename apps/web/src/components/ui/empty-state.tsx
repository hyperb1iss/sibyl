'use client';

import Link from 'next/link';
import type { ReactNode } from 'react';
import {
  AlertTriangle,
  BarChart3,
  Check,
  CheckCircle2,
  Cube,
  Database,
  Flash,
  Globe,
  KanbanBoard,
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
      title="No tasks found"
      description="No tasks match your current filters. Press C or use the button below to create a new task."
      actions={[
        ...(onCreateTask ? [{ label: 'Create Task', onClick: onCreateTask }] : []),
        { label: 'View Projects', href: '/projects', variant: 'secondary' },
      ]}
    />
  );
}

export function ProjectsEmptyState({ onCreateProject }: { onCreateProject?: () => void }) {
  return (
    <EnhancedEmptyState
      icon={<KanbanBoard width={30} height={30} />}
      title="No projects yet"
      description="Projects help you organize related tasks and track progress. Start by creating your first project."
      actions={[
        ...(onCreateProject ? [{ label: 'Create Project', onClick: onCreateProject }] : []),
      ]}
    />
  );
}

export function AllCaughtUpState() {
  return (
    <EnhancedEmptyState
      icon={<Check width={30} height={30} />}
      title="You're all caught up!"
      description="All tasks are complete. Great work! Take a break or start something new."
      variant="success"
      actions={[{ label: 'View Completed', href: '/tasks?status=done', variant: 'secondary' }]}
    />
  );
}

export function SearchEmptyState({ query, onClear }: { query?: string; onClear?: () => void }) {
  if (query) {
    return (
      <EnhancedEmptyState
        icon={<Search width={30} height={30} />}
        title="No results found"
        description={`No matches for "${query}". Try a different search term or browse entities.`}
        variant="filtered"
        actions={[
          ...(onClear ? [{ label: 'Clear search', onClick: onClear }] : []),
          { label: 'Browse Entities', href: '/entities', variant: 'secondary' },
        ]}
      />
    );
  }

  return (
    <EnhancedEmptyState
      icon={<Search width={30} height={30} />}
      title="Search your knowledge"
      description="Enter a query to search across all entities, projects, and tasks."
    />
  );
}

export function SourcesEmptyState({ onAddSource }: { onAddSource?: () => void }) {
  return (
    <EnhancedEmptyState
      icon={<Globe width={30} height={30} />}
      title="No documentation sources"
      description="Add external documentation sources to search alongside your knowledge graph. Crawl API docs, guides, and references."
      actions={[...(onAddSource ? [{ label: 'Add Source', onClick: onAddSource }] : [])]}
    />
  );
}

export function EntitiesEmptyState({
  entityType,
  searchQuery,
  onClearFilter,
}: {
  entityType?: string;
  searchQuery?: string;
  onClearFilter?: () => void;
}) {
  // Search with no results
  if (searchQuery) {
    const filterContext = entityType ? ` in "${entityType}" entities` : '';
    return (
      <EnhancedEmptyState
        icon={<Search width={30} height={30} />}
        title="No matches found"
        description={`No entities matching "${searchQuery}"${filterContext}. Try a different search term.`}
        variant="filtered"
        actions={[...(onClearFilter ? [{ label: 'Clear filters', onClick: onClearFilter }] : [])]}
      />
    );
  }

  // Type filter with no results
  if (entityType) {
    return (
      <EnhancedEmptyState
        icon={<Cube width={30} height={30} />}
        title={`No ${entityType} entities`}
        description={`No entities of type "${entityType}" found. Try a different filter or add some knowledge.`}
        variant="filtered"
        actions={[
          ...(onClearFilter ? [{ label: 'Clear filter', onClick: onClearFilter }] : []),
          { label: 'Add Knowledge', href: '/entities', variant: 'secondary' },
        ]}
      />
    );
  }

  return (
    <EnhancedEmptyState
      icon={<Cube width={30} height={30} />}
      title="No entities yet"
      description="Your knowledge graph is empty. Start by adding patterns, learnings, or importing documentation."
      actions={[
        { label: 'Add Entity', href: '/entities' },
        { label: 'Import Docs', href: '/sources', variant: 'secondary' },
      ]}
    />
  );
}

export function GraphEmptyState() {
  return (
    <EnhancedEmptyState
      icon={<Database width={30} height={30} />}
      title="Graph is empty"
      description="Add some knowledge to see your connections visualized. Entities and their relationships will appear here."
      actions={[
        { label: 'Add Knowledge', href: '/memory' },
        { label: 'Browse Entities', href: '/entities', variant: 'secondary' },
      ]}
    />
  );
}

export function EpicsEmptyState({
  onCreateEpic,
  isFiltered,
}: {
  onCreateEpic?: () => void;
  isFiltered?: boolean;
}) {
  if (isFiltered) {
    return (
      <EnhancedEmptyState
        icon={<Flash width={30} height={30} />}
        title="No epics match your filters"
        description="Try adjusting your search or project filter to find what you're looking for."
        variant="filtered"
      />
    );
  }

  return (
    <EnhancedEmptyState
      icon={<Flash width={30} height={30} />}
      title="No epics yet"
      description="Epics group related tasks into larger initiatives. Create an epic to organize your feature work."
      actions={[
        ...(onCreateEpic ? [{ label: 'Create Epic', onClick: onCreateEpic }] : []),
        { label: 'View Tasks', href: '/tasks', variant: 'secondary' },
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
    title: 'That did not work',
    fill: 'bg-fill-red text-fill-ink',
  },
  warning: {
    icon: <Flash width={30} height={30} />,
    title: 'Heads up',
    fill: 'bg-fill-yellow text-fill-ink',
  },
  offline: {
    icon: <WifiOff width={30} height={30} />,
    title: 'Connection lost',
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
