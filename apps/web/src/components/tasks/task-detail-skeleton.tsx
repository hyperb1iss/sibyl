export function TaskDetailSkeleton() {
  return (
    <div role="status" aria-label="Loading the task" className="flex animate-pulse flex-col gap-1">
      <div className="h-96 bg-sc-bg-elevated" />
      <div className="flex flex-col gap-1 lg:flex-row">
        <div className="h-72 flex-[2.2_1_0] bg-sc-bg-elevated max-lg:flex-none" />
        <div className="h-72 flex-[1_1_0] bg-sc-bg-elevated max-lg:flex-none" />
      </div>
    </div>
  );
}
