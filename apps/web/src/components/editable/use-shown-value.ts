import { useState } from 'react';

/**
 * The value to show: what was just saved, until the fresh one arrives. Without
 * it a field falls back to its old value for as long as the refetch takes, and
 * a second quick edit starts from the list before the first.
 */
export function useShownValue<T>(value: T): [T, (saved: T | null) => void] {
  const current = JSON.stringify(value);
  const [saved, setSaved] = useState<{ over: string; value: T } | null>(null);
  if (saved && saved.over !== current) setSaved(null);

  return [
    saved?.over === current ? saved.value : value,
    next => setSaved(next === null ? null : { over: current, value: next }),
  ];
}
