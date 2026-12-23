/** The shape of the page's body: places to read on the left, the talk on the right. */
export function NetBodySkeleton() {
  return (
    <div className="flex animate-pulse items-start gap-1">
      <div className="flex min-w-0 flex-[1_1_0] flex-col gap-1">
        {Array.from({ length: 5 }).map((_, index) => (
          <div key={index} className="h-20 bg-sc-bg-elevated" />
        ))}
      </div>
      <div className="hidden h-120 flex-[2_1_0] bg-sc-bg-elevated lg:block" />
    </div>
  );
}

/** The whole Messages page while it loads. */
export function NetSkeleton() {
  return (
    <output aria-busy="true" aria-label="Loading messages" className="block">
      <div className="mb-10 h-28 max-w-2xl animate-pulse bg-sc-bg-elevated" />
      <NetBodySkeleton />
    </output>
  );
}
