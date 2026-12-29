'use client';

import Link from 'next/link';
import { type FormEvent, type ReactNode, useEffect, useRef, useState } from 'react';
import { CaptureArticle } from '@/components/memory/capture-article';
import { MemoryArticle } from '@/components/memory/memory-article';
import { RelativeTime, SafeText } from '@/components/net/net-primitives';
import { statusLook } from '@/components/tasks/task-state';
import { X } from '@/components/ui/icons';
import { StatusHex } from '@/components/ui/kind-hex';
import { isNotFound } from '@/lib/api/errors';
import { failureReason } from '@/lib/api/failure-reason';
import type { TaskStatus } from '@/lib/api/work-items';
import { entityHref } from '@/lib/constants/entities';
import { useEntity, useTaskUpdateStatus } from '@/lib/hooks';
import { useRawCapture } from '@/lib/hooks/memory';
import { useSay } from '@/lib/hooks/net';
import { HappeningHex } from './stream-lane';
import type { Happening, Stream } from './streams';

const STATUSES: TaskStatus[] = ['todo', 'doing', 'review', 'blocked', 'done'];

function Shell({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const shell = useRef<HTMLElement>(null);
  useEffect(() => shell.current?.focus({ preventScroll: true }), []);
  return (
    <section
      ref={shell}
      tabIndex={-1}
      aria-label={title}
      className="flex min-h-0 flex-col gap-1 -outline-offset-3 lg:h-full"
    >
      <div className="flex shrink-0 items-center gap-4 bg-sc-bg-elevated py-2 pr-2 pl-6">
        <h2 className="min-w-0 flex-1 truncate text-xl font-bold font-wide">
          <SafeText text={title} />
        </h2>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close"
          className="flex size-11 items-center justify-center text-sc-fg-muted hover:text-sc-fg-primary"
        >
          <X width={22} height={22} />
        </button>
      </div>
      {children}
    </section>
  );
}

/** Says something in the conversation, where every agent in it reads it. */
function Say({
  channel,
  thread,
  onSaid,
}: {
  channel: string;
  thread: string;
  onSaid: (said: { id: string; words: string }) => void;
}) {
  const [words, setWords] = useState('');
  const say = useSay();
  const send = (event: FormEvent) => {
    event.preventDefault();
    const body = words.trim();
    if (!body || say.isPending) return;
    say.mutate(
      { channel, thread: thread || null, body },
      {
        onSuccess: ({ message }) => {
          // What was written since then is the next thing to say.
          setWords(current => (current === words ? '' : current));
          onSaid({ id: message.id, words: body });
        },
      }
    );
  };
  return (
    <form onSubmit={send} className="flex shrink-0 flex-col gap-1">
      <textarea
        value={words}
        onChange={event => setWords(event.target.value)}
        onKeyDown={event => {
          if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) send(event);
        }}
        rows={2}
        aria-label={`Say something in ${channel}`}
        placeholder="steer it: everyone in here reads this"
        className="w-full resize-none bg-sc-bg-elevated px-6 py-4 text-lg placeholder:text-sc-fg-muted"
      />
      <button
        type="submit"
        disabled={!words.trim() || say.isPending}
        className="min-h-13 bg-fill-magenta px-6 text-lg font-bold text-fill-ink disabled:bg-sc-bg-surface disabled:text-sc-fg-muted"
      >
        {say.isPending ? 'saying it…' : 'say it'}
      </button>
      {say.isError && (
        <p role="alert" className="bg-sc-bg-elevated px-6 py-3 text-sc-red">
          That didn't go through. {failureReason(say.error, 'Try it again.')}
        </p>
      )}
    </form>
  );
}

/** Everything in one stream, word for word, and a way to step in. */
export function StreamPanel({
  stream,
  pickedId,
  onPick,
  onClose,
}: {
  stream: Stream;
  /** The one to show first. Otherwise that is the newest. */
  pickedId?: string;
  onPick: (happening: Happening) => void;
  onClose: () => void;
}) {
  const list = useRef<HTMLOListElement>(null);
  // The feed brings a new message a few seconds later. Until then this stands in for it.
  const [said, setSaid] = useState<{ id: string; words: string } | null>(null);
  const waiting = said && !stream.happenings.some(({ id }) => id === said.id) ? said : null;
  const count = stream.happenings.length + (waiting ? 1 : 0);
  // biome-ignore lint/correctness/useExhaustiveDependencies: follows what arrives
  useEffect(() => {
    list.current?.lastElementChild?.scrollIntoView({ block: 'nearest' });
  }, [count]);
  useEffect(() => {
    if (pickedId)
      list.current?.querySelector('[aria-current]')?.scrollIntoView({ block: 'nearest' });
  }, [pickedId]);
  return (
    <Shell title={stream.name} onClose={onClose}>
      <ol
        ref={list}
        className="flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto bg-sc-bg-elevated px-3 py-4"
      >
        {stream.earlier > 0 && (
          <li className="px-3 py-2 text-sc-fg-muted">
            {stream.earlier.toLocaleString('en-US')} more came before{' '}
            {stream.happenings.length > 1 ? 'these' : 'this'}
          </li>
        )}
        {stream.happenings.map(happening => (
          <li
            key={happening.id}
            aria-current={happening.id === pickedId || undefined}
            className="flex items-start gap-4 px-3 py-2 aria-[current=true]:bg-sc-bg-surface"
          >
            <HappeningHex happening={happening} />
            <div className="min-w-0 flex-1">
              <p className="text-sc-fg-muted">
                <span className="font-semibold text-sc-fg-primary">
                  <SafeText text={happening.doer.name} />
                </span>
                <SafeText
                  text={[
                    happening.doer.agent && ` with ${happening.doer.agent}`,
                    happening.look && ` ${happening.verb}`,
                    ', ',
                  ]
                    .filter(Boolean)
                    .join('')}
                />
                <RelativeTime iso={new Date(happening.at).toISOString()} />
              </p>
              {happening.opens ? (
                <button
                  type="button"
                  onClick={() => onPick(happening)}
                  className="mt-0.5 text-left text-lg leading-snug font-semibold break-words hover:underline"
                >
                  <SafeText text={happening.words} />
                </button>
              ) : happening.page ? (
                <Link
                  href={happening.page}
                  className="mt-0.5 block text-lg leading-snug font-semibold break-words hover:underline"
                >
                  <SafeText text={happening.words} />
                </Link>
              ) : (
                <p className="mt-0.5 text-lg leading-snug break-words whitespace-pre-wrap">
                  <SafeText text={happening.words} />
                </p>
              )}
            </div>
          </li>
        ))}
        {waiting && (
          <li className="py-2 pr-3 pl-17">
            <p className="text-sc-fg-muted">you, just now</p>
            <p className="mt-0.5 text-lg leading-snug break-words whitespace-pre-wrap">
              {waiting.words}
            </p>
          </li>
        )}
      </ol>
      {stream.talk && <Say {...stream.talk} onSaid={setSaid} />}
    </Shell>
  );
}

function TaskBody({ id, name }: { id: string; name: string }) {
  const { data: task, dataUpdatedAt } = useEntity(id);
  const update = useTaskUpdateStatus();
  // The one just picked stands until the task has been read again. From then on the task knows.
  const isAhead = update.isPending || (update.isSuccess && dataUpdatedAt < update.submittedAt);
  const status = String((isAhead ? update.variables.status : task?.metadata?.status) ?? '');
  return (
    <div className="flex flex-col gap-6 bg-sc-bg-elevated px-6 py-7">
      <h3 className="text-2xl leading-tight font-extrabold font-wider break-words">
        {task?.name ?? name}
      </h3>
      {task?.description && task.description !== task.name && (
        <p className="text-lg break-words">{task.description}</p>
      )}
      <fieldset className="flex flex-col gap-1">
        <legend className="mb-2 text-sc-fg-muted">where it stands</legend>
        {STATUSES.map(each => (
          <button
            key={each}
            type="button"
            aria-pressed={each === status}
            disabled={!task || update.isPending}
            onClick={() => update.mutate({ id, status: each })}
            className={`flex min-h-12 items-center gap-3.5 px-3 text-left font-semibold transition-colors duration-100 ${each === status ? 'bg-fill-magenta text-fill-ink' : 'bg-sc-bg-dark hover:bg-sc-bg-surface'}`}
          >
            <StatusHex status={each} size="sm" labelled={false} onFill={each === status} />
            {statusLook(each).label}
          </button>
        ))}
        {update.isError && (
          <p role="alert" className="mt-2 text-sc-red">
            That didn't change. Try it again.
          </p>
        )}
      </fieldset>
      <Link href={entityHref(id, 'task')} className="text-lg underline underline-offset-4">
        everything about it
      </Link>
    </div>
  );
}

function Opening({
  what,
  error,
  onRetry,
}: {
  what: 'memory' | 'note';
  error: Error | null;
  onRetry: () => void;
}) {
  if (!error)
    return <p className="bg-sc-bg-elevated px-6 py-8 text-lg text-sc-fg-muted">opening it…</p>;
  return (
    <div role="alert" className="bg-sc-bg-elevated px-6 py-8 text-lg text-sc-fg-muted">
      {isNotFound(error) ? (
        `That ${what} isn't here any more.`
      ) : (
        <>
          <p>
            That {what} didn't load. {failureReason(error)}
          </p>
          <button
            type="button"
            onClick={onRetry}
            className="mt-3 min-h-11 text-sc-fg-primary underline underline-offset-4"
          >
            try again
          </button>
        </>
      )}
    </div>
  );
}

interface Opened {
  happening: Happening & { opens: NonNullable<Happening['opens']> };
  /** The project it belongs to. A conversation is not one. */
  projectName?: string;
  onClose: () => void;
}

function MemoryBody({ happening: { opens, doer }, projectName, onClose }: Opened) {
  const { data: memory, error, refetch } = useEntity(opens.id);
  if (!memory) return <Opening what="memory" error={error} onRetry={() => void refetch()} />;
  return (
    <MemoryArticle
      narrow
      memory={memory}
      projectName={projectName}
      authorName={doer.name}
      detailHref={opens.href}
      onDeleted={onClose}
    />
  );
}

function NoteBody({ happening: { opens, doer, words }, projectName }: Opened) {
  const { data: note, error, refetch } = useRawCapture(opens.id);
  // Everyone in a conversation reads its decisions. The note behind one can be its author's own.
  if (!note && isNotFound(error))
    return (
      <div className="flex flex-col gap-4 bg-sc-bg-elevated px-6 py-8">
        <p className="text-xl font-bold break-words whitespace-pre-wrap">
          <SafeText text={words} />
        </p>
        <p className="text-lg text-sc-fg-muted">
          The note behind this is private to <SafeText text={doer.name} />, or gone.
        </p>
      </div>
    );
  if (!note) return <Opening what="note" error={error} onRetry={() => void refetch()} />;
  return <CaptureArticle capture={note} authorName={doer.name} projectName={projectName} />;
}

/** One thing somebody saved or finished, open to be put right. */
export function HappeningPanel({
  stream,
  ...opened
}: Omit<Opened, 'projectName'> & { stream: Stream }) {
  const { opens, words } = opened.happening;
  const projectName = stream.key.startsWith('project:') ? stream.name : undefined;
  return (
    <Shell title={stream.name} onClose={opened.onClose}>
      <div className="min-h-0 flex-1 overflow-y-auto">
        {opens.kind === 'task' ? (
          <TaskBody id={opens.id} name={words} />
        ) : opens.kind === 'note' ? (
          <NoteBody {...opened} projectName={projectName} />
        ) : (
          <MemoryBody {...opened} projectName={projectName} />
        )}
      </div>
    </Shell>
  );
}
