'use client';

import { type KeyboardEvent, useId, useState } from 'react';
import { toast } from 'sonner';
import { RelativeTime } from '@/components/net/net-primitives';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/input';
import { Markdown } from '@/components/ui/markdown';
import { agentName } from '@/lib/agent-name';
import { useMe } from '@/lib/hooks/auth';
import { useAddTaskNote, useTaskNotes } from '@/lib/hooks/work-items';
import { NamedAvatar } from './named-avatar';

/** What people and agents have said about a task, newest first. */
export function TaskNotesSection({ taskId }: { taskId: string }) {
  const id = useId();
  const [draft, setDraft] = useState('');
  const { data: me } = useMe();
  const { data, isLoading, error } = useTaskNotes(taskId);
  const addNote = useAddTaskNote();
  const notes = data?.notes ?? [];

  const send = async () => {
    const content = draft.trim();
    if (!content || addNote.isPending) return;
    try {
      await addNote.mutateAsync({
        taskId,
        data: { content, author_type: 'user', author_name: me?.user?.name ?? '' },
      });
      setDraft('');
    } catch {
      toast.error("That note wasn't added. Try again.");
    }
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    void send();
  };

  return (
    <section aria-labelledby={id} className="pt-9">
      <h2 id={id} className="mb-4 text-title">
        notes
      </h2>
      <form
        onSubmit={event => {
          event.preventDefault();
          void send();
        }}
        className="flex items-end gap-1"
      >
        <div className="flex-1">
          <Textarea
            aria-label="Add a note"
            placeholder="add a note"
            rows={1}
            value={draft}
            onChange={event => setDraft(event.target.value)}
            onKeyDown={onKeyDown}
            className="field-sizing-content block max-h-60 min-h-13 bg-sc-bg-elevated! text-lg"
          />
        </div>
        <Button type="submit" size="lg" loading={addNote.isPending} disabled={!draft.trim()}>
          add
        </Button>
      </form>
      {isLoading && (
        <div
          role="status"
          aria-label="Loading notes"
          className="mt-1 h-20 animate-pulse bg-sc-bg-elevated"
        />
      )}
      {error && (
        <p className="mt-1 bg-sc-bg-elevated px-5 py-4 text-lg">
          The notes didn't load. Refresh to try again.
        </p>
      )}
      {notes.length > 0 && (
        <ul className="mt-1 flex flex-col gap-1">
          {notes.map(note => {
            const agent = note.author_type === 'agent';
            const author = note.author_name;
            const name = agent ? (author ? agentName(author) : 'An agent') : author || 'Someone';
            return (
              <li key={note.id} className="flex gap-4 bg-sc-bg-elevated px-5 py-4">
                <NamedAvatar name={name} />
                <div className="min-w-0 flex-1">
                  <p>
                    <span className="font-bold">{name}</span>
                    <span className="text-sc-fg-muted">
                      {agent && note.author_name && ', an agent'}
                      {note.created_at && (
                        <>
                          , <RelativeTime iso={note.created_at} />
                        </>
                      )}
                    </span>
                  </p>
                  <Markdown content={note.content} className="mt-0.5 max-w-[42em] text-lg" />
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
