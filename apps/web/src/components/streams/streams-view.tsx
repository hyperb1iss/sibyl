'use client';

import * as DialogPrimitive from '@radix-ui/react-dialog';
import { type FocusEvent, useEffect, useEffectEvent, useRef, useState } from 'react';
import { ConnectAgentModal } from '@/components/dashboard';
import { PersonAvatar } from '@/components/team/person-avatar';
import { Button } from '@/components/ui/button';
import { DialogOverlay, DialogPortal } from '@/components/ui/dialog';
import { ErrorState } from '@/components/ui/empty-state';
import { Plus } from '@/components/ui/icons';
import { useMediaQuery } from '@/lib/hooks';
import { LaneSkeletons } from './lane-skeletons';
import { StreamLane } from './stream-lane';
import { HappeningPanel, StreamPanel } from './stream-panel';
import { ago, type Doer, type Happening, HOUR, type Scale, type Stream } from './streams';
import { useLanes } from './use-lanes';
import { useStreams } from './use-streams';

/** The lanes move along this often. */
const TICK_MS = 4000;

function useTicking(): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), TICK_MS);
    return () => clearInterval(timer);
  }, []);
  return now;
}

/** Who did something in the last hour, and a way for one more to join them. */
function Around({ streams, now }: { streams: Stream[]; now: number }) {
  const [isConnecting, setIsConnecting] = useState(false);
  const doers = new Map<string, Doer>();
  for (const stream of streams)
    for (const { at, doer } of stream.happenings)
      if (now - at < HOUR)
        doers.set(doer.id, { ...doer, agent: doer.agent ?? doers.get(doer.id)?.agent ?? null });
  return (
    <>
      <ul className="flex flex-wrap items-center gap-x-7 gap-y-2 text-lg">
        {[...doers.values()].map(doer => (
          <li key={doer.id} className="flex items-center gap-2.5">
            <PersonAvatar name={doer.name} seed={doer.id} avatarUrl={doer.avatarUrl} />
            {doer.name}
            {doer.agent && <span className="-ml-1 text-sc-fg-muted">with {doer.agent}</span>}
          </li>
        ))}
        <li>
          <button
            type="button"
            onClick={() => setIsConnecting(true)}
            className="flex min-h-11 items-center gap-1.5 text-sc-fg-muted hover:text-sc-fg-primary"
          >
            <Plus width={20} height={20} strokeWidth={2} aria-hidden="true" />
            connect an agent
          </button>
        </li>
      </ul>
      <ConnectAgentModal open={isConnecting} onOpenChange={setIsConnecting} />
    </>
  );
}

function Marks({ scale }: { scale: Scale }) {
  return (
    <div
      aria-hidden="true"
      className="hidden gap-x-8 px-5 pb-2 md:grid md:grid-cols-[minmax(0,18rem)_minmax(0,1fr)]"
    >
      <span />
      <span className="@container relative h-6 text-sc-fg-muted">
        {scale.marks.map(({ label, age, minor }) => (
          <span
            key={label}
            className={`absolute whitespace-nowrap first:right-0 last:left-0 ${minor ? 'hidden @lg:block' : ''}`}
            style={
              age === 0 || age === scale.span
                ? undefined
                : { right: `${ago(-age, 0, scale) * 100}%`, transform: 'translateX(50%)' }
            }
          >
            {label}
          </span>
        ))}
      </span>
    </div>
  );
}

/** The first Escape leaves the field, so that what is written in it is not lost. */
function leaveField({ target }: KeyboardEvent): boolean {
  const field = (target as Element | null)?.closest<HTMLElement>('input, textarea');
  field?.blur();
  return !!field;
}

/** What is going on: every line of work as a lane, moving, and open to a hand. */
export function StreamsView({ projectIds }: { projectIds?: string[] }) {
  const now = useTicking();
  const isWide = useMediaQuery('(min-width: 1024px)');
  const {
    lanes: moving,
    earlier,
    scale,
    isLoading,
    isError,
    lacksTalk,
    retry,
  } = useStreams(projectIds, now);
  const streams = [...moving, ...earlier];
  const [open, setOpen] = useState<{ stream: Stream; picked: Happening | null } | null>(null);
  // Putting something right can take its mark off the lane. What is open stays open.
  const openStream = open && (streams.find(({ key }) => key === open.stream.key) ?? open.stream);
  const picked = open?.picked;

  // Closing goes back to whatever on the page opened it.
  const opener = useRef<HTMLElement | null>(null);
  const goBack = () => opener.current?.focus({ preventScroll: true });
  const show = (stream: Stream, happening: Happening | null) =>
    setOpen({ stream, picked: happening });
  const close = () => {
    setOpen(null);
    goBack();
  };
  const onEscape = useEffectEvent((event: KeyboardEvent) => {
    if (event.key !== 'Escape' || event.defaultPrevented || !open) return;
    if (!leaveField(event)) close();
  });
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => onEscape(event);
    // On the window, so that an open menu or dialog hears it first.
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  // Nothing moves away from under a pointer or a keyboard.
  const [isPointed, setIsPointed] = useState(false);
  const [isFocused, setIsFocused] = useState(false);
  const onBlur = ({ currentTarget, relatedTarget }: FocusEvent) => {
    if (!currentTarget.contains(relatedTarget)) setIsFocused(false);
  };
  const list = useRef<HTMLUListElement>(null);
  // A mark that slides off its lane takes the focus with it, and says nothing.
  // biome-ignore lint/correctness/useExhaustiveDependencies: looks again whenever the lanes move
  useEffect(() => {
    if (!list.current?.contains(document.activeElement)) setIsFocused(false);
  }, [now]);
  const lanes = useLanes(moving, isPointed || isFocused || open !== null);
  const isSolo = new Set(streams.flatMap(({ doers }) => doers.map(({ id }) => id))).size < 2;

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
        pickedId={picked?.id}
        onPick={happening => setOpen({ stream: openStream, picked: happening })}
        onClose={close}
      />
    ));

  return (
    <div
      className={`grid items-start gap-1 ${panel && isWide ? 'lg:grid-cols-[minmax(0,1fr)_25rem]' : ''}`}
    >
      <div
        className="min-w-0"
        // Not every browser moves the focus to a button that is clicked.
        onClickCapture={({ target }) => {
          opener.current = (target as Element).closest('button');
        }}
      >
        <div className="mb-7 flex flex-wrap items-center justify-between gap-x-10 gap-y-4">
          <h1 className="text-title">what's going on</h1>
          <Around streams={streams} now={now} />
        </div>
        {isError ? (
          <ErrorState
            title="This didn't load"
            message="Sibyl didn't say what your agents are up to."
            action={
              <Button variant="secondary" onClick={retry}>
                try again
              </Button>
            }
          />
        ) : isLoading ? (
          <div role="status" aria-label="Loading">
            <LaneSkeletons />
          </div>
        ) : moving.length === 0 ? (
          <p className="bg-sc-bg-elevated px-6 py-10 text-xl">
            Nothing has moved this week. The next thing an agent saves, finishes or says shows up
            here.
          </p>
        ) : (
          <>
            {lacksTalk && (
              <p role="alert" className="mb-5 text-lg text-sc-fg-muted">
                The conversations didn't load.{' '}
                <button
                  type="button"
                  onClick={retry}
                  className="min-h-11 text-sc-fg-primary underline underline-offset-4"
                >
                  try again
                </button>
              </p>
            )}
            <Marks scale={scale} />
            <ul
              ref={list}
              onPointerEnter={() => setIsPointed(true)}
              onPointerLeave={() => setIsPointed(false)}
              onFocus={({ target }) => setIsFocused(target.matches(':focus-visible'))}
              onBlur={onBlur}
              className="flex flex-col gap-1"
            >
              {lanes.map(stream => (
                <StreamLane
                  key={stream.key}
                  stream={stream}
                  now={now}
                  scale={scale}
                  isSolo={isSolo}
                  picked={openStream?.key === stream.key}
                  pickedId={openStream?.key === stream.key ? (picked?.id ?? null) : null}
                  onOpen={opened => show(opened, null)}
                  onPick={show}
                />
              ))}
            </ul>
          </>
        )}
        {earlier.length > 0 && (
          <p className="mt-6 flex flex-wrap items-baseline gap-x-6 gap-y-1 text-lg text-sc-fg-muted">
            earlier
            {earlier.map(stream => (
              <button
                key={stream.key}
                type="button"
                onClick={() => show(stream, null)}
                className="min-h-11 text-left text-sc-fg-primary underline underline-offset-4"
              >
                {stream.name}
              </button>
            ))}
          </p>
        )}
      </div>
      {isWide ? (
        panel && (
          <div className="sticky top-[calc(var(--spacing-header)+1rem)] h-[calc(100dvh-var(--spacing-header)-4.5rem)]">
            {panel}
          </div>
        )
      ) : (
        <DialogPrimitive.Root open={!!panel} onOpenChange={isOpen => !isOpen && setOpen(null)}>
          <DialogPortal>
            <DialogOverlay />
            <DialogPrimitive.Content
              aria-describedby={undefined}
              onEscapeKeyDown={event => leaveField(event) && event.preventDefault()}
              onCloseAutoFocus={goBack}
              className="fixed inset-x-0 bottom-0 z-50 flex max-h-[75dvh] flex-col bg-sc-bg-dark pt-1"
            >
              <DialogPrimitive.Title className="sr-only">{openStream?.name}</DialogPrimitive.Title>
              {panel}
            </DialogPrimitive.Content>
          </DialogPortal>
        </DialogPrimitive.Root>
      )}
    </div>
  );
}
