'use client';

import { useSearchParams } from 'next/navigation';
import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from 'react';
import { useGraphMap } from '@/lib/hooks';
import type { Light } from './hive/hive-colors';
import { type Grouping, hiveFrom } from './hive/hive-data';

/** Kinds pulled out of other memories. There are thousands, and they drown out the rest. */
const EXTRA: ReadonlySet<string> = new Set(['topic', 'concept']);
const NONE: ReadonlySet<string> = new Set();

/** Mirrors the open memory in the address, so the view can be linked and reloaded. */
function writeSelection(id: string | null) {
  const url = new URL(window.location.href);
  if (url.searchParams.get('selected') === id) return;
  if (id) url.searchParams.set('selected', id);
  else url.searchParams.delete('selected');
  window.history.replaceState(null, '', url);
}

/**
 * What is on the map, what is picked, and how it is arranged. The map always
 * holds every project; several of them picked together are lit up in it.
 */
export function useGraphPage(projects: string[]) {
  const requestedId = useSearchParams().get('selected');
  const query = useGraphMap();
  const [selectedId, setSelectedId] = useState(requestedId);
  const [grouping, setGrouping] = useState<Grouping>('project');
  const [light, setLight] = useState<Light>('newest');
  const [term, setTerm] = useState('');
  const [pickedKinds, setPicked] = useState(NONE);
  const [withExtra, setWithExtra] = useState(false);

  const data = useMemo(() => (query.data ? hiveFrom(query.data) : null), [query.data]);
  const counts = useMemo(() => {
    const byKind = new Map<string, number>();
    data?.kind.forEach(kind => {
      byKind.set(data.kinds[kind], (byKind.get(data.kinds[kind]) ?? 0) + 1);
    });
    return byKind;
  }, [data]);
  const extraKinds = [...EXTRA].filter(kind => counts.has(kind));
  // Where there is nothing else, that is the map.
  const isOnlyExtra = extraKinds.length > 0 && extraKinds.length === counts.size;
  const hidden = withExtra || isOnlyExtra ? NONE : EXTRA;
  const picked = useMemo(
    () => new Set([...pickedKinds].filter(kind => !hidden.has(kind))),
    [pickedKinds, hidden]
  );
  const kinds = useMemo(
    () =>
      [...counts]
        .filter(([kind]) => !hidden.has(kind))
        .map(([kind, count]) => ({ kind, count }))
        .sort((a, b) => b.count - a.count),
    [counts, hidden]
  );
  const shown = kinds.reduce((sum, { count }) => sum + count, 0);

  const typed = term.trim();
  const settled = useDeferredValue(typed);
  // Typing may run ahead of the map when there is a lot on it. Clearing never waits.
  const searched = typed && settled;
  const wanted = searched.toLowerCase();
  const names = useMemo(() => data?.names.map(name => name.toLowerCase()) ?? [], [data]);
  const matches = useMemo(() => {
    const isSeveral = projects.length > 1;
    if (!data || (!wanted && picked.size === 0 && !isSeveral)) return null;
    const isOn = data.kinds.map(
      kind => !hidden.has(kind) && (picked.size === 0 || picked.has(kind))
    );
    const isIn = data.projects.map(({ id }) => !isSeveral || projects.includes(id));
    const found: number[] = [];
    names.forEach((name, index) => {
      if (isOn[data.kind[index]] && isIn[data.project[index]] && name.includes(wanted))
        found.push(index);
    });
    return found;
  }, [data, names, wanted, picked, hidden, projects]);

  const select = useCallback((id: string | null) => {
    setSelectedId(id);
    writeSelection(id);
  }, []);

  // A link to another memory while the map is already open.
  const askedFor = useRef(requestedId);
  useEffect(() => {
    if (requestedId === askedFor.current) return;
    askedFor.current = requestedId;
    setSelectedId(requestedId);
  }, [requestedId]);

  // A memory opened from a link shows itself, even among kinds that are left out.
  const selectedAt = useMemo(
    () => (data && selectedId ? data.ids.indexOf(selectedId) : -1),
    [data, selectedId]
  );
  const isLeftOut =
    data !== null && selectedAt >= 0 && hidden.has(data.kinds[data.kind[selectedAt]]);
  useEffect(() => {
    if (isLeftOut) setWithExtra(true);
  }, [isLeftOut]);

  const nextMatch = useCallback(() => {
    if (!data || !matches || matches.length === 0) return;
    const at = matches.indexOf(selectedAt);
    select(data.ids[matches[(at + 1) % matches.length]]);
  }, [data, matches, selectedAt, select]);

  const clearSearch = useCallback(() => {
    setTerm('');
    setPicked(NONE);
  }, []);

  return {
    data,
    isLoading: query.isLoading,
    error: query.error,
    retry: query.refetch,
    selectedId,
    select,
    isOnMap: selectedAt >= 0,
    grouping,
    setGrouping,
    light,
    setLight,
    term,
    setTerm,
    searched,
    picked,
    setPicked,
    clearSearch,
    matches,
    nextMatch,
    kinds,
    hidden,
    shown,
    extra:
      extraKinds.length > 0 && !isOnlyExtra
        ? {
            kinds: extraKinds,
            count: extraKinds.reduce((sum, kind) => sum + (counts.get(kind) ?? 0), 0),
            shown: withExtra,
            onToggle: () => {
              // An open topic would bring them all straight back.
              if (
                withExtra &&
                data &&
                selectedAt >= 0 &&
                EXTRA.has(data.kinds[data.kind[selectedAt]])
              )
                select(null);
              setWithExtra(!withExtra);
            },
          }
        : null,
  };
}
