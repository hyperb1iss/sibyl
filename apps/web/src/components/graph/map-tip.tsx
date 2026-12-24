'use client';

import { useLayoutEffect, useRef } from 'react';
import { countOf } from '@/components/home/home-format';
import { KindHex } from '@/components/ui/kind-hex';
import { getEntityLabel } from '@/lib/constants/entities';
import { dayWords, weekWords } from './graph-words';
import type { HiveView } from './hive/hive';
import type { HiveData } from './hive/hive-data';

const APART = 12;
const EDGE = 12;

/** Names what the pointer is on, right beside it. */
export function MapTip({
  data,
  hovered,
  weekly,
}: {
  data: HiveData;
  hovered: NonNullable<HiveView['hovered']>;
  weekly: boolean;
}) {
  const tip = useRef<HTMLDivElement>(null);
  const { cell, territory, at } = hovered;

  useLayoutEffect(() => {
    const box = tip.current;
    const room = box?.parentElement;
    if (!box || !room) return;
    const x = Math.min(at.x + APART, room.clientWidth - box.offsetWidth - EDGE);
    const y = Math.min(at.y + APART, room.clientHeight - box.offsetHeight - EDGE);
    box.style.transform = `translate(${Math.max(EDGE, x)}px, ${Math.max(EDGE, y)}px)`;
  });

  let name: string | undefined;
  let line: string | undefined;
  if (cell !== null) {
    const project = data.projects[data.project[cell]];
    const person = data.people[data.person[cell]];
    const recalled = data.recalled[cell];
    name = data.names[cell];
    line = [
      `${getEntityLabel(data.kinds[data.kind[cell]])}${project.id ? ` in ${project.name}` : ''}`,
      person.id && person.name,
      dayWords(data.born[cell]),
      recalled > 0 &&
        `used ${recalled === 1 ? 'once' : `${recalled.toLocaleString('en-US')} times`}`,
    ]
      .filter(Boolean)
      .join(', ');
  } else if (territory) {
    name = weekly ? weekWords(territory.id) : territory.name;
    line = countOf(territory.count, 'thing');
  }
  if (!name) return null;

  return (
    <div
      ref={tip}
      aria-hidden="true"
      className="pointer-events-none absolute top-0 left-0 z-10 flex max-w-sm items-center gap-3 bg-sc-fg-primary px-4 py-2.5 text-sc-bg-dark"
    >
      {cell !== null && <KindHex type={data.kinds[data.kind[cell]]} size="sm" labelled={false} />}
      <span className="min-w-0">
        <span className="line-clamp-3 font-bold font-wide leading-tight break-words">{name}</span>
        <span className="block text-sm">{line}</span>
      </span>
    </div>
  );
}
