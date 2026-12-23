/** The shape of one memory's page while it loads. */
export function MemoryPageSkeleton() {
  return (
    <div aria-hidden="true" className="flex animate-pulse flex-col gap-1">
      <div className="h-96 bg-sc-bg-elevated" />
      <div className="h-32 bg-sc-bg-elevated" />
      <div className="h-14 bg-sc-bg-elevated" />
    </div>
  );
}
