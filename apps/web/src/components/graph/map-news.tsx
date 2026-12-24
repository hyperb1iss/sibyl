'use client';

import { useEffect, useRef, useState } from 'react';
import { KindHex } from '@/components/ui/kind-hex';
import { getEntityLabel } from '@/lib/constants/entities';
import type { HiveData } from './hive/hive-data';

const SHOWN_MS = 7000;

/** The newest thing on the map in `data` that `known` did not have. */
function arrivalIn(data: HiveData, known: HiveData, hidden: ReadonlySet<string>): number | null {
  const ids = new Set(known.ids);
  let newest: number | null = null;
  data.ids.forEach((id, index) => {
    if (ids.has(id) || hidden.has(data.kinds[data.kind[index]])) return;
    if (newest === null || data.born[index] > data.born[newest]) newest = index;
  });
  return newest;
}

interface MapNewsProps {
  data: HiveData;
  /** Kinds the map leaves out, which land nowhere. */
  hidden: ReadonlySet<string>;
  onOpen: (id: string) => void;
}

/** Says who saved what, while it lands on the map. */
export function MapNews({ data, hidden, onOpen }: MapNewsProps) {
  const known = useRef(data);
  const [news, setNews] = useState<{ data: HiveData; index: number } | null>(null);

  useEffect(() => {
    const index = known.current === data ? null : arrivalIn(data, known.current, hidden);
    known.current = data;
    if (index !== null) setNews({ data, index });
  }, [data, hidden]);

  useEffect(() => {
    if (!news) return;
    const timer = setTimeout(() => setNews(null), SHOWN_MS);
    return () => clearTimeout(timer);
  }, [news]);

  if (!news) return null;
  const { index } = news;
  const kind = news.data.kinds[news.data.kind[index]];
  const label = getEntityLabel(kind);
  const what = `${/^[aeiou]/.test(label) ? 'an' : 'a'} ${label}`;
  const person = news.data.people[news.data.person[index]];
  const project = news.data.projects[news.data.project[index]];
  return (
    <button
      key={news.data.ids[index]}
      type="button"
      onClick={() => onOpen(news.data.ids[index])}
      className="map-news flex min-h-11 max-w-full items-center gap-3 bg-sc-bg-dark pr-4 text-left"
    >
      <KindHex type={kind} size="sm" labelled={false} />
      <span className="min-w-0 truncate">
        {person.id ? (
          <>
            <b>{person.name}</b> saved {what}
          </>
        ) : (
          `${what} was saved`
        )}
        {project.id && ` in ${project.name}`}
      </span>
    </button>
  );
}
