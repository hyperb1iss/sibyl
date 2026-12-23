import { useEffect, useRef } from 'react';

/** Below the width where the list and the picked thing stand side by side. */
const HOLD_STILL = 'max-lg:[overflow-anchor:none]';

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

  // On a phone the page is short until the picked thing has loaded. When it grows, Chrome's scroll
  // anchoring goes back to where the list was scrolled, which puts the top out of view again.
  useEffect(() => {
    const page = topRef.current?.closest('main');
    if (!pickedId || !page) return;
    page.classList.add(HOLD_STILL);
    return () => page.classList.remove(HOLD_STILL);
  }, [pickedId]);

  return topRef;
}
