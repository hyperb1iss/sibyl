import { LaneSkeletons } from '@/components/streams/lane-skeletons';
import { BoardSkeleton } from '@/components/tasks/kanban-board';
import { Skeleton, SkeletonList } from '@/components/ui/spinner';

/** Home: what is going on, lane by lane. */
export function HomeSkeleton() {
  return (
    <div>
      <h1 className="mb-7 text-title">what's going on</h1>
      <LaneSkeletons />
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
