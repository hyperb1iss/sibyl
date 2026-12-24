'use client';

import { useEffect, useMemo, useState } from 'react';
import { PersonAvatar } from '@/components/team/person-avatar';
import { useMediaQuery, useProjects } from '@/lib/hooks';
import { useTeamActivity } from '@/lib/hooks/activity';
import { useNetFeed } from '@/lib/hooks/net';
import { StreamLane } from './stream-lane';
import { HappeningPanel, StreamPanel } from './stream-panel';
import { ago, type Doer, type Happening, lastAt, MARKS, type Stream, streamsFrom } from './streams';

/** The lanes move along this often. */
const TICK_MS = 4000;
/** A stream that has been still this long steps back. */
const QUIET_MS = 3 * 60 * 60_000;
const AROUND_MS = 60 * 60_000;

function useTicking(): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), TICK_MS);
    return () => clearInterval(timer);
  }, []);
  return now;
}

function Around({ streams, now }: { streams: Stream[]; now: number }) {
  const doers = new Map<string, Doer>();
  for (const stream of streams)
    for (const { at, doer } of stream.happenings)
      if (now - at < AROUND_MS)
        doers.set(doer.id, { ...doer, agent: doer.agent ?? doers.get(doer.id)?.agent ?? null });
  return (
    <ul className="flex flex-wrap gap-x-7 gap-y-2">
      {[...doers.values()].map(doer => (
        <li key={doer.id} className="flex items-center gap-2.5 text-lg">
          <PersonAvatar name={doer.name} seed={doer.id} avatarUrl={doer.avatarUrl} />
          {doer.name}
          {doer.agent && <span className="-ml-1 text-sc-fg-muted">with {doer.agent}</span>}
        </li>
      ))}
    </ul>
  );
}

function Marks() {
  return (
    <div
      aria-hidden="true"
      className="hidden gap-x-8 px-5 pb-2 md:grid md:grid-cols-[minmax(0,18rem)_minmax(0,1fr)]"
    >
      <span />
      <span className="@container relative h-6 text-sc-fg-muted">
        {MARKS.map(({ label, age }) => (
          <span
            key={label}
            // A narrow lane has room for its two ends and the middle.
            className={`absolute whitespace-nowrap first:right-0 last:left-0 ${age === 10 * 60_000 || age === 6 * 60 * 60_000 ? 'hidden @lg:block' : ''}`}
            style={
              label === 'now' || label === 'a day'
                ? undefined
                : { right: `${ago(-age, 0) * 100}%`, transform: 'translateX(50%)' }
            }
          >
            {label}
          </span>
        ))}
      </span>
    </div>
  );
}

/** This many lanes at the top belong to whatever moved last. */
const HOT = 4;

/**
 * The lanes in the order they are shown. One that starts moving further down rises
 * to the top. The rest keep their places, and all of them do while `isHeld`.
 */
function useLanes(moving: Stream[], isHeld: boolean): Stream[] {
  const [order, setOrder] = useState<string[]>([]);
  const hot = moving.slice(0, HOT).map(({ key }) => key);
  const isNew = (key: string) => !order.includes(key);
  const rising = hot.filter(key => isNew(key) || (!isHeld && order.indexOf(key) >= HOT));
  const added = moving.map(({ key }) => key).filter(key => isNew(key) && !hot.includes(key));
  if (rising.length + added.length > 0) {
    const stay = order.filter(key => !rising.includes(key));
    setOrder([
      ...rising,
      ...stay.filter(key => hot.includes(key)),
      ...added,
      ...stay.filter(key => !hot.includes(key)),
    ]);
  }
  return order.flatMap(key => moving.find(stream => stream.key === key) ?? []);
}

/** What is going on: every line of work as a lane, moving, and open to a hand. */
export function StreamsView({ projectIds }: { projectIds?: string[] }) {
  const now = useTicking();
  const isWide = useMediaQuery('(min-width: 1024px)');
  const { data: activity } = useTeamActivity({ window: '24h', projectIds });
  const { data: feed } = useNetFeed(null, null);
  const { data: projects } = useProjects();
  const projectNames = useMemo(
    () => new Map((projects?.entities ?? []).map(({ id, name }) => [id, name])),
    [projects]
  );
  const streams = useMemo(
    () =>
      streamsFrom(
        activity?.recent ?? [],
        projectIds?.length
          ? (feed?.messages ?? []).filter(
              ({ project_id }) => project_id && projectIds.includes(project_id)
            )
          : (feed?.messages ?? []),
        projectNames
      ),
    [activity, feed, projectNames, projectIds]
  );
  const [open, setOpen] = useState<{ stream: Stream; picked: Happening | null } | null>(null);
  // Putting something right can take its mark off the lane. What is open stays open.
  const openStream = open && (streams.find(({ key }) => key === open.stream.key) ?? open.stream);
  const picked = open?.picked;
  const close = () => setOpen(null);

  const pick = (stream: Stream, happening: Happening) => setOpen({ stream, picked: happening });
  const ready = activity && feed && projects;
  const moving = ready ? streams.filter(stream => now - lastAt(stream) < QUIET_MS) : [];
  const quiet = streams.filter(stream => !moving.includes(stream));
  const isSolo = new Set(streams.flatMap(({ doers }) => doers.map(({ id }) => id))).size < 2;
  const [isHeld, setIsHeld] = useState(false);
  const lanes = useLanes(moving, isHeld || open !== null);

  const panel =
    openStream &&
    (picked?.opens ? (
      <HappeningPanel
        key={picked.id}
        happening={{ ...picked, opens: picked.opens }}
        stream={openStream}
        onClose={close}
      />
    ) : (
      <StreamPanel
        key={openStream.key}
        stream={openStream}
        onPick={happening => pick(openStream, happening)}
        onClose={close}
      />
    ));

  return (
    <div
      className={`grid items-start gap-1 ${panel && isWide ? 'lg:grid-cols-[minmax(0,1fr)_25rem]' : ''}`}
    >
      <div className="min-w-0">
        <div className="mb-7 flex flex-wrap items-center justify-between gap-x-10 gap-y-4">
          <h1 className="text-title">what's going on</h1>
          <Around streams={streams} now={now} />
        </div>
        <Marks />
        {!ready ? (
          <div role="status" aria-label="Loading" className="flex flex-col gap-1">
            {[0, 1, 2, 3].map(row => (
              <span key={row} className="h-28 animate-pulse bg-sc-bg-elevated" />
            ))}
          </div>
        ) : moving.length > 0 ? (
          <ul
            onPointerEnter={() => setIsHeld(true)}
            onPointerLeave={() => setIsHeld(false)}
            className="flex flex-col gap-1"
          >
            {lanes.map(stream => (
              <StreamLane
                key={stream.key}
                stream={stream}
                now={now}
                isSolo={isSolo}
                picked={openStream?.key === stream.key}
                pickedId={openStream?.key === stream.key ? (picked?.id ?? null) : null}
                onOpen={opened => setOpen({ stream: opened, picked: null })}
                onPick={pick}
              />
            ))}
          </ul>
        ) : (
          <p className="bg-sc-bg-elevated px-6 py-10 text-xl">
            Nothing has moved for a while. The next thing an agent saves, finishes or says shows up
            here.
          </p>
        )}
        {quiet.length > 0 && (
          <p className="mt-6 flex flex-wrap items-baseline gap-x-6 gap-y-1 text-lg text-sc-fg-muted">
            earlier today
            {quiet.map(stream => (
              <button
                key={stream.key}
                type="button"
                onClick={() => setOpen({ stream, picked: null })}
                className="min-h-11 text-sc-fg-primary underline underline-offset-4"
              >
                {stream.name}
              </button>
            ))}
          </p>
        )}
      </div>
      {panel &&
        (isWide ? (
          <div className="sticky top-[calc(var(--spacing-header)+1rem)] h-[calc(100dvh-var(--spacing-header)-4.5rem)]">
            {panel}
          </div>
        ) : (
          <div className="fixed inset-x-0 bottom-0 z-50 flex max-h-[75dvh] flex-col overflow-y-auto bg-sc-bg-dark pt-1">
            {panel}
          </div>
        ))}
    </div>
  );
}
