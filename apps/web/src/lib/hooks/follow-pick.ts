import { useEffect, useRef } from 'react';

/**
 * For a list beside whatever is picked from it, which take turns on a phone.
 * Picking brings the top of the picked thing into view, and going back returns
 * to its row. Nothing moves when it can already be seen.
 *
 * Rows have the ID `rowPrefix` + their own. Put `topRef` on an empty element at the top of the picked thing.
 */
export function useFollowPick(pickedId: string | null, rowPrefix: string) {
  const topRef = useRef<HTMLDivElement>(null);
  const lastPicked = useRef(pickedId);

  useEffect(() => {
    const from = lastPicked.current;
    if (from === pickedId) return;
    lastPicked.current = pickedId;
    const target = pickedId ? topRef.current : document.getElementById(`${rowPrefix}${from}`);
    target?.scrollIntoView?.({ block: 'nearest' });
  }, [pickedId, rowPrefix]);

  return topRef;
}
