/** Fills the window under the header, whatever is or is not drawn yet. */
export const GRAPH_PAGE =
  '-mb-14 flex h-[calc(100dvh-5.5rem)] min-h-120 flex-col gap-4 pb-4 md:h-[calc(100dvh-7rem)] md:gap-5 md:pb-6';

const CELLS = ['w-24', 'w-40', 'w-32', 'w-20'];

export function GraphMapSkeleton() {
  return (
    <div
      aria-hidden="true"
      className="flex min-h-0 flex-1 animate-pulse flex-wrap content-center items-center justify-center gap-8"
    >
      {CELLS.map(width => (
        <span key={width} className={`hex bg-sc-bg-elevated ${width}`} />
      ))}
    </div>
  );
}

export function GraphPageSkeleton() {
  return (
    <output className={GRAPH_PAGE} aria-busy="true" aria-label="Loading the graph">
      <span className="block h-[clamp(2.75rem,5.6vw,5rem)] w-2/3 animate-pulse bg-sc-bg-elevated" />
      <GraphMapSkeleton />
    </output>
  );
}
