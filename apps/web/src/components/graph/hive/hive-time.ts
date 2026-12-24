/** The order things were saved in, stretched so that a replay is never dull. */
export interface Timeline {
  /** Cells that are on the map, oldest first. */
  order: Uint32Array;
  /** When each cell appears, as a share of the whole replay. */
  births: Float32Array;
}

export function timelineOf(born: Float64Array, shown: Uint8Array): Timeline {
  const order = Uint32Array.from(born.keys())
    .filter(index => shown[index] === 1)
    .sort((a, b) => born[a] - born[b]);
  const births = new Float32Array(born.length);
  const first = born[order[0]] ?? 0;
  const span = Math.max(1, (born[order[order.length - 1]] ?? 1) - first);
  order.forEach((index, rank) => {
    // Half by the calendar and half by count, so quiet months pass quickly
    // and a busy one still reads as a burst.
    const share = (born[index] - first) / span;
    births[index] = 0.45 * share + 0.55 * (rank / order.length);
  });
  return { order, births };
}

/** How many of a sorted list are at or below a value. */
export function countUpTo(length: number, at: (rank: number) => number, value: number): number {
  let low = 0;
  let high = length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (at(middle) <= value) low = middle + 1;
    else high = middle;
  }
  return low;
}

/** The date a replay has reached, and how much is on the map by then. */
export function momentAt({ order, births }: Timeline, born: Float64Array, reached: number) {
  const count = countUpTo(order.length, rank => births[order[rank]], reached);
  return { count, date: born[order[Math.max(0, Math.min(count, order.length) - 1)]] ?? 0 };
}
