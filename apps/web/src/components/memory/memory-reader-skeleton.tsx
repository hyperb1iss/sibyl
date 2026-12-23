export function MemoryReaderSkeleton() {
  return (
    <div role="status" aria-label="Loading memories" className="flex animate-pulse gap-1">
      <div className="flex flex-[1_1_0] flex-col gap-1">
        {Array.from({ length: 8 }).map((_, index) => (
          <div key={index} className="h-20 bg-sc-bg-elevated" />
        ))}
      </div>
      <div className="hidden flex-[1.7_1_0] bg-sc-bg-elevated lg:block" />
    </div>
  );
}
