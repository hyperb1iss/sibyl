import { RowsSkeleton } from '@/components/entities/browse-skeleton';

/** The shape of the activity page while it loads. */
export function ActivitySkeleton() {
  return (
    <div>
      <h1 className="mb-8 text-display">activity</h1>
      <div className="grid animate-pulse gap-1 sm:grid-cols-2">
        <div className="h-32 bg-sc-bg-elevated" />
        <div className="h-32 bg-sc-bg-elevated" />
      </div>
      <RowsSkeleton className="mt-20" />
    </div>
  );
}
