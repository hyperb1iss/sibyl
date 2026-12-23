export function EpicsSkeleton() {
  return (
    <div role="status" aria-label="Loading epics" className="animate-pulse">
      <div className="mb-8 h-20 max-w-2xl bg-sc-bg-elevated" />
      <div className="mb-6 h-24 bg-sc-bg-elevated" />
      <div className="flex flex-col gap-1">
        {Array.from({ length: 5 }).map((_, index) => (
          <div key={index} className="h-24 bg-sc-bg-elevated" />
        ))}
      </div>
    </div>
  );
}

export function EpicDetailSkeleton() {
  return (
    <div role="status" aria-label="Loading the epic" className="flex animate-pulse flex-col gap-1">
      <div className="h-88 bg-sc-bg-elevated" />
      <div className="h-24 bg-sc-bg-elevated" />
      <div className="mt-9 h-60 bg-sc-bg-elevated" />
    </div>
  );
}
