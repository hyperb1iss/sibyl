'use client';

import { useId, useState } from 'react';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/input';
import { Markdown } from '@/components/ui/markdown';

/** What the work taught, so the next person or agent starts there. */
export function TaskLearnings({
  learnings,
  onSave,
}: {
  learnings: string | undefined;
  onSave: (learnings: string) => Promise<void>;
}) {
  const id = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const editing = draft !== null || !learnings;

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
    <section
      aria-labelledby={id}
      className="bg-sc-bg-elevated px-[clamp(1.375rem,3vw,2.75rem)] pt-6 pb-7"
    >
      <div className="mb-3 flex items-baseline justify-between gap-6">
        <h2 id={id} className="text-title">
          what it taught us
        </h2>
        {!editing && (
          <button
            type="button"
            onClick={() => setDraft(learnings ?? '')}
            className="text-lg text-sc-fg-muted underline underline-offset-4 hover:text-sc-fg-primary"
          >
            edit
          </button>
        )}
      </div>
      {editing ? (
        <form
          onSubmit={event => {
            event.preventDefault();
            void save();
          }}
        >
          <Textarea
            aria-labelledby={id}
            rows={draft === null ? 2 : 6}
            value={draft ?? ''}
            onChange={event => setDraft(event.target.value)}
            placeholder="Something you wish you'd known at the start."
            className="text-lg"
          />
          {draft !== null && (
            <div className="mt-1 flex gap-1">
              <Button type="submit" loading={saving} disabled={!learnings && !draft.trim()}>
                save
              </Button>
              <Button variant="secondary" onClick={() => setDraft(null)}>
                cancel
              </Button>
            </div>
          )}
        </form>
      ) : (
        <Markdown content={learnings} className="max-w-[42em] text-lg" />
      )}
    </section>
  );
}
