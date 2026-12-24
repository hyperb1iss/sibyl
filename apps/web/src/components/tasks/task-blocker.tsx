'use client';

import { useId, useState } from 'react';
import { HEAD_ACTION, HEAD_FIELD } from './work-head';

/** What a blocked task is waiting on, or a place to say so. */
export function TaskBlocker({
  reason,
  onSave,
}: {
  reason: string | undefined;
  onSave: (reason: string) => Promise<void>;
}) {
  const id = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  if (reason && draft === null) {
    return (
      <div className="flex flex-wrap items-end gap-x-6 gap-y-3 bg-fill-ink px-5 py-4 text-fill-paper">
        <div className="min-w-0 flex-[1_1_16rem]">
          <p className="font-semibold">waiting on</p>
          <p className="text-2xl leading-snug font-bold font-wide break-words whitespace-pre-line">
            {reason}
          </p>
        </div>
        <button
          type="button"
          onClick={() => setDraft(reason)}
          className="min-h-11 font-semibold underline underline-offset-4"
        >
          change
        </button>
      </div>
    );
  }

  const save = async () => {
    setSaving(true);
    try {
      await onSave((draft ?? '').trim());
      setDraft(null);
    } catch {
      // The caller says what went wrong; the words stay in the field.
    } finally {
      setSaving(false);
    }
  };

  return (
    <form
      onSubmit={event => {
        event.preventDefault();
        void save();
      }}
      className="flex flex-wrap items-end gap-1"
    >
      <label className="flex-[1_1_16rem] font-bold" htmlFor={id}>
        what is it waiting on?
        <input
          id={id}
          value={draft ?? ''}
          onChange={event => setDraft(event.target.value)}
          className={HEAD_FIELD}
        />
      </label>
      <button
        type="submit"
        disabled={saving || (!reason && !draft?.trim())}
        className={`${HEAD_ACTION} min-h-[3.4rem]!`}
      >
        {saving ? 'saving…' : 'save'}
      </button>
      {reason && (
        <button
          type="button"
          onClick={() => setDraft(null)}
          className={`${HEAD_ACTION} min-h-[3.4rem]!`}
        >
          cancel
        </button>
      )}
    </form>
  );
}
