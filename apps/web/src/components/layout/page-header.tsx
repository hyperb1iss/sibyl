import type { ReactNode } from 'react';

interface PageHeaderProps {
  /** Page title - only use when it provides context beyond the breadcrumb */
  title?: string;
  /** Description text shown below title or as standalone */
  description?: string;
  /** Metadata shown on the right (e.g., counts, status) */
  meta?: ReactNode;
  /** Action buttons shown on the right */
  action?: ReactNode;
  /** Whether this is a compact header (no title, just description + actions) */
  compact?: boolean;
}

/**
 * Page header component for consistent page layouts.
 *
 * Use cases:
 * - `compact` mode: Description + actions bar (most list pages)
 * - Full mode: Title + description + actions (detail pages with custom titles)
 */
export function PageHeader({ title, description, action, meta, compact }: PageHeaderProps) {
  const controls = (meta || action) && (
    <div className="flex shrink-0 flex-wrap items-center gap-3">
      {meta && <div className="text-sc-fg-muted">{meta}</div>}
      {action}
    </div>
  );

  if (compact || !title) {
    if (!description && !controls) return null;
    return (
      <div className="mb-6 flex flex-wrap items-center justify-between gap-x-8 gap-y-3">
        {description && <p className="text-lg text-sc-fg-muted">{description}</p>}
        {controls}
      </div>
    );
  }

  return (
    <div className="mb-8 flex flex-wrap items-end justify-between gap-x-8 gap-y-4">
      <div className="min-w-0">
        <h1 className="text-display lowercase">{title}</h1>
        {description && <p className="mt-4 max-w-2xl text-xl text-sc-fg-muted">{description}</p>}
      </div>
      {controls}
    </div>
  );
}
