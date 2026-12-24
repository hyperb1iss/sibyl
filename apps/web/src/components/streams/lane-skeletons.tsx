/** Lanes on their way. */
export function LaneSkeletons() {
  return (
    <div className="flex flex-col gap-1">
      {[0, 1, 2, 3].map(lane => (
        <span key={lane} className="h-28 animate-pulse bg-sc-bg-elevated" />
      ))}
    </div>
  );
}
