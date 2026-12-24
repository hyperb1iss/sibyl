'use client';

import { type RefObject, useEffect, useEffectEvent, useState } from 'react';
import type { Theme } from '@/lib/theme';
import { Hive, type HiveOptions, NOTHING_IN_VIEW } from './hive/hive';
import type { Light } from './hive/hive-colors';
import type { Grouping, HiveData } from './hive/hive-data';
import { hivePaint, type KindIcons, kindRank, loadKindIcons } from './hive-paint';

interface HiveProps {
  data: HiveData | null;
  theme: Theme;
  /** Less motion was asked for. */
  still: boolean;
  grouping: Grouping;
  light: Light;
  hidden: ReadonlySet<string>;
  /** The only cells to light, or null for all of them. */
  matches: number[] | null;
  selectedId: string | null;
  margin: HiveOptions['margin'];
  onPick: HiveOptions['onPick'];
}

/** Puts the map in `stage` and keeps it in step with the page. */
export function useHive(stage: RefObject<HTMLElement | null>, props: HiveProps) {
  const { data, theme, still, grouping, light, hidden, matches, selectedId } = props;
  const [view, setView] = useState(NOTHING_IN_VIEW);
  const [made, setMade] = useState<{ hive: Hive; icons: KindIcons } | null>(null);
  const [failed, setFailed] = useState(false);
  // Counts up when the browser takes the graphics context, to start over.
  const [life, setLife] = useState(0);
  const margin = useEffectEvent(props.margin);
  const pick = useEffectEvent(props.onPick);
  const start = useEffectEvent((icons: KindIcons) => {
    if (!stage.current) return null;
    return new Hive(stage.current, {
      paint: hivePaint(theme, icons),
      family: getComputedStyle(stage.current).fontFamily,
      kindRank,
      still,
      margin: open => margin(open),
      onView: setView,
      onPick: id => pick(id),
      onLost: () => setLife(count => count + 1),
    });
  });

  // biome-ignore lint/correctness/useExhaustiveDependencies: a new life or motion setting starts the map over
  useEffect(() => {
    let hive: Hive | null = null;
    let gone = false;
    setFailed(false);
    document.fonts.ready
      .then(loadKindIcons)
      .then(icons => {
        if (gone) return;
        hive = start(icons);
        if (hive) setMade({ hive, icons });
      })
      .catch(() => !gone && setFailed(true));
    return () => {
      gone = true;
      hive?.dispose();
      setMade(null);
      setView(NOTHING_IN_VIEW);
    };
  }, [still, life]);

  // Everything that shapes the first arrangement comes before the data does.
  const hive = made?.hive;
  useEffect(() => made?.hive.setPaint(hivePaint(theme, made.icons)), [made, theme]);
  useEffect(() => hive?.hide(hidden), [hive, hidden]);
  useEffect(() => hive?.group(grouping), [hive, grouping]);
  useEffect(() => hive?.setLight(light), [hive, light]);
  useEffect(() => {
    if (data) hive?.setData(data);
  }, [hive, data]);
  useEffect(() => hive?.find(matches), [hive, matches]);
  // biome-ignore lint/correctness/useExhaustiveDependencies: it may only now be on the map
  useEffect(() => hive?.open(selectedId), [hive, selectedId, data, hidden]);

  return { hive: hive ?? null, view, failed };
}
