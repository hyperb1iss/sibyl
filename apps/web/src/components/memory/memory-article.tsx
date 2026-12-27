'use client';

import Link from 'next/link';
import { type ReactNode, useEffect, useId, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { toast } from 'sonner';
import { RelativeTime } from '@/components/net/net-primitives';
import { HeadIcon, headTitle } from '@/components/tasks/work-head';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { EntityIcon } from '@/components/ui/entity-icon';
import { EditPencil, Network } from '@/components/ui/icons';
import { Markdown } from '@/components/ui/markdown';
import type { Entity } from '@/lib/api';
import { entityHref, getEntityFill, getEntityLabel } from '@/lib/constants/entities';
import { useDeleteEntity, useUpdateEntity } from '@/lib/hooks';
import { descriptionRepeatsContent, editedWords, memoryText } from '@/lib/memory-text';
import { COPY_IS_LEFT } from './correction-actions';
import { noteBehind } from './memory-words';
import { SourceCorrectionDialog } from './source-correction-dialog';

const ACTION =
  'inline-flex min-h-12 items-center gap-2.5 bg-fill-ink px-5 font-semibold text-fill-paper transition-colors duration-100 hover:bg-fill-slate disabled:opacity-60';
const FIELD =
  'w-full border-b-3 border-transparent bg-fill-ink px-4 py-3 text-fill-paper focus:border-fill-paper focus:outline-none';
const CONNECTIONS = 4;

function Edit({
  memory,
  onDone,
  onDelete,
  onCorrected,
}: {
  memory: Entity;
  onDone: () => void;
  onDelete: () => void;
  onCorrected: () => void;
}) {
  const id = useId();
  const note = noteBehind(memory);
  const update = useUpdateEntity();
  const nameRef = useRef<HTMLInputElement>(null);
  // The button that opened this form is gone, so the keyboard goes where the work is.
  useEffect(() => nameRef.current?.focus(), []);
  const [before] = useState({
    name: memory.name,
    summary: memory.description ?? '',
    content: memory.content || memory.description || '',
    // A memory often holds one text in both fields, and then there is one thing to fix.
    oneText:
      !memory.description?.trim() ||
      !memory.content?.trim() ||
      descriptionRepeatsContent(memory.description, memory.content),
  });
  const { oneText } = before;
  const [name, setName] = useState(before.name);
  const [summary, setSummary] = useState(before.summary);
  const [content, setContent] = useState(before.content);

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    const updates = editedWords(before, { name: name.trim(), summary, content }, oneText);
    if (Object.keys(updates).length > 0) {
      try {
        await update.mutateAsync({ id: memory.id, updates });
        toast.success('Fixed');
      } catch {
        toast.error("That didn't save. Try again.");
        return;
      }
    }
    onDone();
  };

  return (
    <form onSubmit={save} className="flex flex-1 flex-col gap-5">
      <label className="block font-bold" htmlFor={`${id}-name`}>
        title
        <input
          ref={nameRef}
          id={`${id}-name`}
          required
          value={name}
          onChange={event => setName(event.target.value)}
          className={`${FIELD} mt-1.5 text-2xl font-bold font-wide`}
        />
      </label>
      {!oneText && (
        <label className="block font-bold" htmlFor={`${id}-summary`}>
          in short
          <textarea
            id={`${id}-summary`}
            rows={3}
            value={summary}
            onChange={event => setSummary(event.target.value)}
            className={`${FIELD} mt-1.5 font-normal`}
          />
        </label>
      )}
      <label className="flex flex-1 flex-col font-bold" htmlFor={`${id}-content`}>
        what it says
        <textarea
          id={`${id}-content`}
          rows={10}
          value={content}
          onChange={event => setContent(event.target.value)}
          className={`${FIELD} mt-1.5 flex-1 text-lg font-normal`}
        />
      </label>
      {note && (
        <p className="font-semibold">
          The words it has now stay in its history. If they hold a password, delete it instead, and
          change the password.
        </p>
      )}
      <div className="flex flex-wrap gap-1">
        <button type="submit" disabled={update.isPending} className={ACTION}>
          {update.isPending ? 'saving…' : 'save'}
        </button>
        <button type="button" onClick={onDone} className={ACTION}>
          cancel
        </button>
        {note ? (
          <SourceCorrectionDialog
            sourceId={note}
            copied
            label={memory.name}
            trigger="delete or hide it"
            onApplied={onCorrected}
            className={`${ACTION} ml-auto`}
          />
        ) : (
          <button type="button" onClick={onDelete} className={`${ACTION} ml-auto`}>
            delete this memory
          </button>
        )}
      </div>
    </form>
  );
}

/** One memory, set large on the color of its kind. Longer text reads below it. */
export function MemoryArticle({
  memory,
  projectName,
  authorName,
  detailHref,
  partial = false,
  narrow = false,
  onDeleted,
  children,
}: {
  memory: Entity;
  projectName?: string;
  authorName?: string;
  /** Where the memory's own page is, when this is not it. */
  detailHref?: string;
  /** Only a list row so far, with its text cut short. Saving that would lose the rest. */
  partial?: boolean;
  /** In a panel beside something else, where a poster of a title has no room. */
  narrow?: boolean;
  onDeleted: () => void;
  children?: ReactNode;
}) {
  const [editing, setEditing] = useState(false);
  const editButton = useRef<HTMLButtonElement>(null);
  const [confirming, setConfirming] = useState(false);
  const remove = useDeleteEntity();
  const { lead, body } = memoryText(memory);
  const savedAt = memory.created_at ?? memory.updated_at;
  const projectId = memory.metadata?.project_id;
  // The project is named at the top already.
  const connected = (memory.related ?? []).filter(item => item.id !== projectId);

  const handleDelete = async () => {
    try {
      await remove.mutateAsync({ id: memory.id, entityType: memory.entity_type });
      toast.success('Deleted');
      onDeleted();
    } catch {
      toast.error("That didn't delete. Try again.");
      setConfirming(false);
    }
  };

  return (
    <article className="flex min-h-full flex-col gap-1">
      <div
        className={`flex flex-1 flex-col gap-6 px-[clamp(1.375rem,3vw,2.75rem)] pt-8 pb-9 ${getEntityFill(memory.entity_type)}`}
      >
        <p className="flex items-center gap-2.5 text-lg leading-snug font-semibold">
          <EntityIcon type={memory.entity_type} size={24} className="shrink-0" />
          <span className="min-w-0">
            {getEntityLabel(memory.entity_type)}
            {projectName && typeof projectId === 'string' && (
              <>
                {' in '}
                <Link href={`/projects/${projectId}`} className="hover:underline">
                  {projectName}
                </Link>
              </>
            )}
          </span>
        </p>
        {editing ? (
          <Edit
            memory={memory}
            onDone={() => {
              flushSync(() => setEditing(false));
              editButton.current?.focus();
            }}
            onDelete={() => setConfirming(true)}
            onCorrected={onDeleted}
          />
        ) : (
          <>
            <h1
              className={
                narrow
                  ? 'text-2xl leading-tight font-extrabold font-wider break-words'
                  : headTitle(memory.name)
              }
            >
              {memory.name}
            </h1>
            {lead && lead !== memory.name && (
              <p
                className={`max-w-[26em] leading-snug font-medium break-words ${narrow ? 'text-lg' : 'text-xl'}`}
              >
                {lead}
              </p>
            )}
            <div className="mt-auto flex flex-wrap gap-x-14 gap-y-5 pt-6">
              {(authorName || savedAt) && (
                <div>
                  <p className="font-bold">saved by</p>
                  <p>
                    {authorName ? `${authorName}, ` : ''}
                    {savedAt && <RelativeTime iso={savedAt} />}
                  </p>
                </div>
              )}
              {connected.length > 0 && (
                <div className="min-w-0">
                  <p className="font-bold">connected to</p>
                  <ul>
                    {connected.slice(0, CONNECTIONS).map(item => (
                      <li key={`${item.relationship}-${item.id}`}>
                        <Link
                          href={entityHref(item.id, item.entity_type)}
                          className="underline underline-offset-4"
                        >
                          {item.name}
                        </Link>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
            <div className="flex flex-wrap gap-1">
              <button
                ref={editButton}
                type="button"
                disabled={partial}
                onClick={() => setEditing(true)}
                className={ACTION}
              >
                <HeadIcon icon={EditPencil} />
                fix this memory
              </button>
              <Link href={`/graph?selected=${memory.id}`} className={ACTION}>
                <HeadIcon icon={Network} />
                see it in the graph
              </Link>
              {detailHref && (
                <Link href={detailHref} className={ACTION}>
                  details
                </Link>
              )}
            </div>
          </>
        )}
      </div>
      {body && !editing && (
        <div className="bg-sc-bg-elevated px-[clamp(1.375rem,3vw,2.75rem)] py-8 text-lg">
          <Markdown content={body} className="max-w-[42em]" />
        </div>
      )}
      {children}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Delete this memory?"
        description={`Every agent on the team forgets it, and that can't be undone. ${COPY_IS_LEFT}`}
        confirmLabel="Delete"
        variant="danger"
        loading={remove.isPending}
        onConfirm={handleDelete}
      />
    </article>
  );
}
