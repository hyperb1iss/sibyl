import { useState } from 'react';
import type { Stream } from './streams';

/** This many lanes at the top belong to whatever moved last. */
const HOT = 4;

/**
 * The lanes in the order they are shown. One that starts moving further down rises
 * to the top. The rest keep their places, and all of them do while `isHeld`.
 */
export function useLanes(moving: Stream[], isHeld: boolean): Stream[] {
  const [order, setOrder] = useState<string[]>([]);
  const [waiting, setWaiting] = useState<string[]>([]);
  const keys = moving.map(({ key }) => key);
  const shown = order.filter(key => keys.includes(key));
  const added = keys.filter(key => !shown.includes(key));
  const hot = keys.slice(0, HOT);
  const rising = hot.filter(
    key => added.includes(key) || waiting.includes(key) || shown.indexOf(key) >= HOT
  );
  if (isHeld) {
    // A new one waits at the bottom, where it moves nothing.
    if (added.length > 0) {
      setOrder([...shown, ...added]);
      setWaiting([...waiting, ...added]);
    }
  } else if (rising.length + added.length + waiting.length > 0) {
    setWaiting([]);
    const stay = shown.filter(key => !rising.includes(key));
    setOrder([
      ...rising,
      ...stay.filter(key => hot.includes(key)),
      ...added.filter(key => !hot.includes(key)),
      ...stay.filter(key => !hot.includes(key)),
    ]);
  }
  return order.flatMap(key => moving.find(stream => stream.key === key) ?? []);
}
