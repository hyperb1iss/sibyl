export function SourceRowsSkeleton() {
  return (
    <div role="status" aria-label="Loading sources" className="flex animate-pulse flex-col gap-1">
      {[0, 1, 2].map(row => (
        <div
          key={row}
          className="flex h-20 items-center gap-4.5 bg-sc-bg-elevated px-4.5 max-sm:h-32"
        >
          <div className="hex w-10 shrink-0 bg-sc-bg-surface" />
          <div className="flex-1 space-y-2.5">
            <div className="h-5 w-2/5 bg-sc-bg-highlight" />
            <div className="h-4 w-1/3 bg-sc-bg-highlight" />
          </div>
        </div>
      ))}
    </div>
  );
}

const TITLE = 'h-[clamp(3rem,7vw,5.5rem)] animate-pulse bg-sc-bg-elevated';

export function SourcesSkeleton() {
  return (
    <div>
      <div className={`mb-8 w-3/4 ${TITLE}`} />
      <SourceRowsSkeleton />
    </div>
  );
}

/** A big block over a list, the shape of one source and of one page. */
export function SourceDetailSkeleton({ label }: { label: string }) {
  return (
    <div role="status" aria-label={label} className="flex animate-pulse flex-col gap-1">
      <div className="h-72 bg-sc-bg-elevated" />
      {[0, 1, 2, 3].map(row => (
        <div key={row} className="h-20 bg-sc-bg-elevated" />
      ))}
    </div>
  );
}
