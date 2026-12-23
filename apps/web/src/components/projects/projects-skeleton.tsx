export function ProjectsSkeleton() {
  return (
    <div role="status" aria-label="Loading projects" className="animate-pulse">
      <div className="mb-8 h-20 max-w-2xl bg-sc-bg-elevated" />
      <div className="flex items-start gap-1">
        <div className="flex flex-[1_1_0] flex-col gap-1">
          {Array.from({ length: 5 }).map((_, index) => (
            <div key={index} className="h-24 bg-sc-bg-elevated" />
          ))}
        </div>
        <div className="hidden flex-[2.2_1_0] flex-col gap-1 lg:flex">
          <div className="h-88 bg-sc-bg-elevated" />
          <div className="h-24 bg-sc-bg-elevated" />
          <div className="h-60 bg-sc-bg-elevated" />
        </div>
      </div>
    </div>
  );
}
