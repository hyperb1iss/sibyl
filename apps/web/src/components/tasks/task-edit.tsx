'use client';

import { useId, useState } from 'react';
import { toast } from 'sonner';
import type { Entity } from '@/lib/api/graph';
import { useUpdateEntity } from '@/lib/hooks/graph';
import { descriptionRepeatsContent, editedWords } from '@/lib/memory-text';
import { HEAD_ACTION, HEAD_FIELD, WorkHeadForm } from './work-head';

/** The words as the form opens, and whether they are one text saved in both fields. */
function wordsOf(task: Entity) {
  // A task with no text of its own comes back with its title in both fields.
  const own = (text: string | null | undefined) => {
    const words = text?.trim() ?? '';
    return words === task.name ? '' : words;
  };
  const summary = own(task.description);
  const content = own(task.content);
  return {
    name: task.name,
    summary,
    content: content || summary,
    oneText: !summary || !content || descriptionRepeatsContent(summary, content),
  };
}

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
  const [before] = useState(() => wordsOf(task));
  const { oneText } = before;
  const [name, setName] = useState(before.name);
  const [summary, setSummary] = useState(before.summary);
  const [details, setDetails] = useState(before.content);

  const save = async () => {
    const after = { name: name.trim(), summary: summary.trim(), content: details.trim() };
    const updates = editedWords(before, after, oneText);
    if (Object.keys(updates).length > 0) {
      try {
        await update.mutateAsync({ id: task.id, updates });
        toast.success('Saved');
      } catch {
        toast.error("That didn't save. Try again.");
        return;
      }
    }
    onDone();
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
