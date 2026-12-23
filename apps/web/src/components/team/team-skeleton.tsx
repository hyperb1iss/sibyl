import { PeopleGrid } from './people-grid';

/** The shape of the feed: a kind's block, then the row beside it. */
export function TeamFeedSkeleton() {
  return (
    <div className="flex animate-pulse flex-col gap-1">
      {Array.from({ length: 6 }).map((_, index) => (
        <div key={index} className="flex h-20">
          <div className="w-32 shrink-0 bg-sc-bg-surface" />
          <div className="flex-1 bg-sc-bg-elevated" />
        </div>
      ))}
    </div>
  );
}

export function TeamBodySkeleton() {
  return (
    <div className="flex flex-col gap-16">
      <PeopleGrid>
        {Array.from({ length: 2 }).map((_, index) => (
          <div
            key={index}
            className="flex h-72 w-full animate-pulse items-start bg-sc-bg-elevated p-7"
          >
            <div className="hex w-24 shrink-0 bg-sc-bg-surface sm:w-30" />
          </div>
        ))}
      </PeopleGrid>
      <TeamFeedSkeleton />
    </div>
  );
}

/** The whole People page while it loads. */
export function TeamSkeleton() {
  return (
    <output aria-busy="true" aria-label="Loading team activity" className="block">
      <div className="mb-12 h-36 max-w-2xl animate-pulse bg-sc-bg-elevated" />
      <TeamBodySkeleton />
    </output>
  );
}
