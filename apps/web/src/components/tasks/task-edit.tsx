'use client';

import { useId, useState } from 'react';
import { toast } from 'sonner';
import type { Entity } from '@/lib/api/graph';
import { useUpdateEntity } from '@/lib/hooks/graph';
import { descriptionRepeatsContent } from '@/lib/memory-text';
import { HEAD_ACTION, HEAD_FIELD, WorkHeadForm } from './work-head';

/** A task's words, in place of its head. */
export function TaskEdit({
  task,
  fill,
  onDone,
}: {
  task: Entity;
  fill: string;
  onDone: () => void;
}) {
  const id = useId();
  const update = useUpdateEntity();
  // A task with no text of its own comes back with its title in both fields.
  const own = (text: string | null | undefined) => (text && text !== task.name ? text : '');
  const description = own(task.description);
  const content = own(task.content);
  // One text saved in both fields is one thing to fix, and saving it must not
  // leave the old words behind in the other.
  const oneText = !description || !content || descriptionRepeatsContent(description, content);
  const [name, setName] = useState(task.name);
  const [summary, setSummary] = useState(description);
  const [details, setDetails] = useState(content || description);

  const save = async () => {
    try {
      await update.mutateAsync({
        id: task.id,
        updates: {
          name: name.trim(),
          description: (oneText ? details : summary).trim(),
          content: details.trim(),
        },
      });
      toast.success('Saved');
      onDone();
    } catch {
      toast.error("That didn't save. Try again.");
    }
  };

  return (
    <WorkHeadForm fill={fill} onSubmit={() => void save()}>
      <label className="font-bold" htmlFor={`${id}-name`}>
        title
        <input
          id={`${id}-name`}
          required
          value={name}
          onChange={event => setName(event.target.value)}
          className={`${HEAD_FIELD} text-2xl! font-bold! font-wide`}
        />
      </label>
      {!oneText && (
        <label className="font-bold" htmlFor={`${id}-summary`}>
          in short
          <textarea
            id={`${id}-summary`}
            rows={3}
            value={summary}
            onChange={event => setSummary(event.target.value)}
            className={HEAD_FIELD}
          />
        </label>
      )}
      <label className="font-bold" htmlFor={`${id}-details`}>
        what needs doing
        <textarea
          id={`${id}-details`}
          rows={9}
          value={details}
          onChange={event => setDetails(event.target.value)}
          className={HEAD_FIELD}
        />
      </label>
      <div className="flex flex-wrap gap-1">
        <button type="submit" disabled={update.isPending} className={HEAD_ACTION}>
          {update.isPending ? 'saving…' : 'save'}
        </button>
        <button type="button" onClick={onDone} className={HEAD_ACTION}>
          cancel
        </button>
      </div>
    </WorkHeadForm>
  );
}
