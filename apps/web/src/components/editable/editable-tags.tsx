'use client';

import { type KeyboardEvent, type ReactNode, useId, useState } from 'react';
import { X } from '@/components/ui/icons';
import { useShownValue } from './use-shown-value';

interface EditableTagsProps {
  values: string[];
  /** Reject to keep the old list. */
  onSave: (values: string[]) => Promise<void> | void;
  /** The button that adds one: "add a tag". */
  addLabel?: string;
  disabled?: boolean;
  suggestions?: string[];
  /** A mark in front of each word, such as a person's hexagon. */
  mark?: (word: string) => ReactNode;
}

/** A short list of words you can add to and take from. */
export function EditableTags({
  values,
  onSave,
  addLabel = 'add one',
  disabled = false,
  suggestions = [],
  mark,
}: EditableTagsProps) {
  const listId = useId();
  const [shown, setShown] = useShownValue(values);
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const save = async (next: string[]) => {
    setSaving(true);
    setShown(next);
    try {
      await onSave(next);
    } catch {
      setShown(null);
    } finally {
      setSaving(false);
    }
  };

  const add = () => {
    const word = draft?.trim();
    if (word && !shown.includes(word)) void save([...shown, word]);
    return Boolean(word);
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      setDraft(null);
    } else if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
      // Stay open for the next one; Enter on nothing means done.
      event.preventDefault();
      setDraft(add() ? '' : null);
    } else if (event.key === 'Backspace' && !draft && shown.length > 0) {
      void save(shown.slice(0, -1));
    }
  };

  return (
    <div className={`flex flex-wrap items-center gap-x-2 gap-y-1 ${saving ? 'opacity-60' : ''}`}>
      {shown.map(word => (
        <span
          key={word}
          className="inline-flex min-h-11 max-w-full items-stretch bg-sc-bg-highlight font-medium"
        >
          {mark && <span className="flex pl-1.5">{mark(word)}</span>}
          <span className={`min-w-0 self-center py-1 pl-3 break-words ${disabled ? 'pr-3' : ''}`}>
            {word}
          </span>
          {!disabled && (
            <button
              type="button"
              disabled={saving}
              onClick={() => void save(shown.filter(other => other !== word))}
              aria-label={`Remove ${word}`}
              className="flex w-11 shrink-0 items-center justify-center text-sc-fg-muted transition-colors duration-100 hover:bg-fill-red hover:text-fill-ink"
            >
              <X width={16} height={16} aria-hidden="true" />
            </button>
          )}
        </span>
      ))}
      {!disabled &&
        (draft === null ? (
          <button
            type="button"
            onClick={() => setDraft('')}
            className="min-h-11 text-sc-fg-muted underline decoration-2 underline-offset-4 hover:text-sc-fg-primary"
          >
            {addLabel}
          </button>
        ) : (
          <>
            <input
              // biome-ignore lint/a11y/noAutofocus: it replaces the button that was just pressed
              autoFocus
              type="text"
              value={draft}
              list={suggestions.length > 0 ? listId : undefined}
              aria-label={addLabel}
              placeholder={addLabel}
              onChange={event => setDraft(event.target.value)}
              onKeyDown={onKeyDown}
              onBlur={() => {
                add();
                setDraft(null);
              }}
              className="min-h-11 w-44 border-b-3 border-sc-cyan bg-sc-bg-highlight px-3 focus:outline-none"
            />
            {suggestions.length > 0 && (
              <datalist id={listId}>
                {suggestions
                  .filter(word => !shown.includes(word))
                  .map(word => (
                    <option key={word} value={word} />
                  ))}
              </datalist>
            )}
          </>
        ))}
    </div>
  );
}
