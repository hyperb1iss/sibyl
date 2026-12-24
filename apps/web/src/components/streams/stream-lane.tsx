'use client';

import { motion } from 'motion/react';
import { memo, useLayoutEffect, useRef, useState } from 'react';
import { RelativeTime, SafeText } from '@/components/net/net-primitives';
import { PersonAvatar } from '@/components/team/person-avatar';
import { HexIcon } from '@/components/ui/kind-hex';
import { type Happening, lastAt, placeOnTrack, type Stream } from './streams';

/** A hexagon and the gap beside it. */
const STEP = 44;
/** Anything newer than this is still arriving. */
const FRESH_MS = 90_000;
const NOTHING_YET = { placed: [], more: 0 };

export function HappeningHex({ happening }: { happening: Happening }) {
  const { doer, look } = happening;
  if (look) return <HexIcon icon={look.icon} fill={look.fill} />;
  return (
    <PersonAvatar
      name={doer.name}
      seed={doer.id}
      avatarUrl={doer.avatarUrl}
      className="w-10! text-base!"
    />
  );
}

function Track({
  happenings,
  now,
  pickedId,
  onPick,
}: {
  happenings: Happening[];
  now: number;
  pickedId: string | null;
  onPick: (happening: Happening) => void;
}) {
  const track = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  // Whatever is here when the lane appears is not news.
  const [opened] = useState(now);
  useLayoutEffect(() => {
    if (!track.current) return;
    const watch = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    watch.observe(track.current);
    return () => watch.disconnect();
  }, []);
  // What just arrived takes its place quickly, so the others make room as quickly.
  const [counted, setCounted] = useState({ count: happenings.length, at: 0 });
  if (counted.count !== happenings.length) setCounted({ count: happenings.length, at: now });
  // A lane that changes its width puts its marks in place at once. Reading the layout
  // settles them there, before they are told to flow again.
  const [settled, setSettled] = useState(0);
  useLayoutEffect(() => {
    track.current?.getBoundingClientRect();
    setSettled(width);
  }, [width]);
  const { placed, more } = width > 0 ? placeOnTrack(happenings, now, width, STEP) : NOTHING_YET;

  return (
    <div ref={track} className="relative h-12">
      <span
        aria-hidden="true"
        className={`absolute top-1/2 right-0 h-1 -translate-y-1/2 bg-sc-bg-dark ${more > 0 ? 'left-14' : 'left-0'}`}
      />
      {more > 0 && (
        <span className="absolute top-1/2 left-0 -translate-y-1/2 text-sc-fg-muted tabular-nums">
          +{more}
        </span>
      )}
      {placed.map(({ happening, x }) => (
        <button
          key={happening.id}
          type="button"
          onClick={() => onPick(happening)}
          aria-pressed={pickedId === happening.id}
          aria-label={`${happening.doer.name} ${happening.verb}: ${happening.words}`}
          title={`${happening.doer.name} ${happening.verb}: ${happening.words}`}
          style={{
            transform: `translateX(${x}px)`,
            transitionDuration: settled !== width ? '0s' : counted.at === now ? '400ms' : undefined,
          }}
          className="stream-hex absolute top-0 left-0 flex h-12 w-10 items-center justify-center"
        >
          <span
            className={`flex items-center justify-center transition-transform duration-100 hover:scale-115 ${pickedId === happening.id ? 'hex scale-115 bg-fill-magenta p-1' : ''} ${happening.at > opened ? 'stream-landing' : ''}`}
          >
            <HappeningHex happening={happening} />
          </span>
        </button>
      ))}
    </div>
  );
}

/** One line of work: who is on it, what has gone by, and the last thing that happened. */
export const StreamLane = memo(function StreamLane({
  stream,
  now,
  isSolo,
  picked,
  pickedId,
  onOpen,
  onPick,
}: {
  stream: Stream;
  now: number;
  /** Only one person is at work here, so naming them on every line says nothing. */
  isSolo: boolean;
  /** The stream itself is open beside the lanes. */
  picked: boolean;
  pickedId: string | null;
  onOpen: (stream: Stream) => void;
  onPick: (stream: Stream, happening: Happening) => void;
}) {
  const last = stream.happenings.at(-1);
  const isFresh = now - lastAt(stream) < FRESH_MS;
  return (
    <motion.li
      layout="position"
      transition={{ duration: 0.55, ease: [0.2, 0.8, 0.2, 1] }}
      className={`grid items-center gap-x-8 gap-y-2 px-5 py-4 transition-colors duration-300 md:grid-cols-[minmax(0,18rem)_minmax(0,1fr)] ${picked ? 'bg-sc-bg-surface' : 'bg-sc-bg-elevated'}`}
    >
      <button type="button" onClick={() => onOpen(stream)} className="group min-w-0 text-left">
        <span className="line-clamp-2 text-xl leading-tight font-bold font-wide break-words group-hover:underline">
          <SafeText text={stream.name} />
        </span>
        <span className="mt-1 block truncate text-sc-fg-muted">
          <SafeText
            text={[stream.about, isSolo ? null : stream.doers.map(({ name }) => name).join(' and ')]
              .filter(Boolean)
              .join(', ')}
          />
        </span>
      </button>
      <div className="min-w-0">
        <Track
          happenings={stream.happenings}
          now={now}
          pickedId={pickedId}
          onPick={happening => onPick(stream, happening)}
        />
        {last && (
          <p
            key={last.id}
            className={`mt-1 flex items-baseline gap-2 ${isFresh ? 'stream-words' : 'text-sc-fg-muted'}`}
          >
            <span className="min-w-0 truncate">
              <span className={isFresh ? 'font-semibold' : ''}>
                {!isSolo && <SafeText text={`${last.doer.name} `} />}
                {last.verb}
              </span>
              : <SafeText text={last.words} />
            </span>
            <span className="ml-auto shrink-0 text-sc-fg-muted">
              <RelativeTime iso={new Date(last.at).toISOString()} />
            </span>
          </p>
        )}
      </div>
    </motion.li>
  );
});
