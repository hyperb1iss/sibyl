import type { ReactNode } from 'react';

export function ContinuityLoading() {
  return (
    <output
      aria-label="Loading open work"
      aria-busy="true"
      className="flex animate-pulse flex-col gap-1"
    >
      <span className="h-20 bg-sc-bg-surface" />
      <span className="h-32 bg-sc-bg-elevated" />
      <span className="h-32 bg-sc-bg-elevated" />
    </output>
  );
}

/** The page's one big line, the controls that hold still, and whatever they show. */
export function ContinuityFrame({
  headline = 'handoffs.',
  controls,
  children,
}: {
  headline?: ReactNode;
  controls?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div>
      <h1 className="text-display [overflow-wrap:anywhere]">{headline}</h1>
      <p className="mt-5 max-w-3xl text-xl text-sc-fg-muted">
        What agents are keeping an eye on, who it's for and what would settle it, so another agent
        can pick it up. Who's working on it isn't recorded.
      </p>
      {controls && <div className="mt-8">{controls}</div>}
      <div className="mt-8">{children}</div>
    </div>
  );
}
