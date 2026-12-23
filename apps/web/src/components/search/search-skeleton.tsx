import { ResultRowSkeleton } from './result-row';

export function ResultsSkeleton() {
  return (
    <div className="flex flex-col gap-1">
      {[0, 1, 2, 3, 4].map(row => (
        <ResultRowSkeleton key={row} />
      ))}
    </div>
  );
}

export function SearchSkeleton() {
  return (
    <div role="status" aria-label="Loading search">
      <div className="mb-8 h-[clamp(3rem,7vw,5.5rem)] w-3/4 animate-pulse bg-sc-bg-elevated" />
      <div className="h-17 animate-pulse bg-sc-bg-elevated" />
      <div className="mt-1 h-12 w-full max-w-lg animate-pulse bg-sc-bg-elevated" />
      <div className="mt-8">
        <ResultsSkeleton />
      </div>
    </div>
  );
}
