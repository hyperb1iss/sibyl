/** The shape of a page that opens on a question, while it loads. */
export function FormPageSkeleton({ heading }: { heading: string }) {
  return (
    <div>
      <h1 className="mb-8 text-display">{heading}</h1>
      <div aria-hidden="true" className="flex animate-pulse flex-col gap-1">
        <div className="h-32 bg-sc-bg-elevated" />
        <div className="h-28 bg-sc-bg-elevated" />
      </div>
    </div>
  );
}
