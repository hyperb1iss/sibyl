/** The shape of the browse page while it loads. */
export function BrowseSkeleton() {
  return (
    <div>
      <h1 className="mb-8 text-display">memories</h1>
      <div className="animate-pulse">
        <div className="grid grid-cols-2 gap-1 sm:grid-cols-3 lg:grid-cols-6">
          {['a', 'b', 'c', 'd', 'e', 'f'].map(key => (
            <div key={key} className="h-32 bg-sc-bg-elevated" />
          ))}
        </div>
        <RowsSkeleton className="mt-20" />
      </div>
    </div>
  );
}

export function RowsSkeleton({ className = '' }: { className?: string }) {
  return (
    <div aria-hidden="true" className={`flex animate-pulse flex-col gap-1 ${className}`}>
      {['a', 'b', 'c', 'd', 'e', 'f'].map(key => (
        <div key={key} className="h-24 bg-sc-bg-elevated" />
      ))}
    </div>
  );
}
