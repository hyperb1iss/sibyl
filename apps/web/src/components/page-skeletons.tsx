import { BoardSkeleton } from '@/components/tasks/kanban-board';
import { Skeleton, SkeletonList } from '@/components/ui/spinner';

/** Home: the headline and what needs you, beside the project hexagons. */
export function HomeSkeleton() {
  return (
    <div className="grid items-start gap-x-12 gap-y-10 xl:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
      <div className="space-y-4">
        <Skeleton className="h-16 w-4/5" />
        <Skeleton className="h-16 w-3/5" />
        <div className="grid grid-cols-2 gap-1 pt-3 sm:grid-cols-4">
          {['moving', 'review', 'next', 'waiting'].map(tile => (
            <Skeleton key={tile} className="h-22" />
          ))}
        </div>
      </div>
      <div className="flex justify-center gap-1">
        {['left', 'middle', 'right'].map(cell => (
          <div key={cell} className="hex w-1/4 max-w-40 animate-pulse bg-sc-bg-highlight" />
        ))}
      </div>
    </div>
  );
}

/** The task board, column by column. */
export function TasksSkeleton() {
  return (
    <div>
      <h1 className="mb-8 text-display">tasks</h1>
      <BoardSkeleton />
    </div>
  );
}

/** Any other page: a headline and rows. */
export function GenericPageSkeleton() {
  return (
    <div>
      <Skeleton className="mb-8 h-16 w-2/3 max-w-xl" />
      <SkeletonList count={5} />
    </div>
  );
}
