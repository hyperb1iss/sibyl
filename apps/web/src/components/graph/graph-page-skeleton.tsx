/** The map fills everything under the header, out to the edges of the window. */
export const GRAPH_PAGE =
  'relative -mx-[clamp(16px,3.4vw,48px)] -mt-4 -mb-14 h-[calc(100dvh-var(--spacing-header))] min-h-120 overflow-hidden bg-sc-bg-dark md:-mt-6';
/** What lies on the map keeps the margins of any other page. */
export const GRAPH_INSET = 'px-[clamp(16px,3.4vw,48px)]';

const CELLS = ['w-24', 'w-56', 'w-40', 'w-16'];

export function GraphMapSkeleton() {
  return (
    <div
      aria-hidden="true"
      className="absolute inset-0 flex animate-pulse items-center justify-center gap-6 pt-16"
    >
      {CELLS.map(width => (
        <span key={width} className={`hex bg-sc-bg-elevated ${width}`} />
      ))}
    </div>
  );
}

export function GraphPageSkeleton() {
  return (
    <output className={`block ${GRAPH_PAGE}`} aria-busy="true" aria-label="Loading the graph">
      <GraphMapSkeleton />
      <span className={`block pt-4 md:pt-6 ${GRAPH_INSET}`}>
        <span className="block h-[clamp(2.75rem,5.6vw,5rem)] w-1/2 animate-pulse bg-sc-bg-elevated" />
      </span>
    </output>
  );
}
