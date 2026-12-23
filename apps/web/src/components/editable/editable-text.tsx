'use client';

import { type KeyboardEvent, useEffect, useRef, useState } from 'react';
import { useShownValue } from './use-shown-value';

interface EditableTextProps {
  value: string;
  /** Reject to keep the field open with what was typed. */
  onSave: (value: string) => Promise<void> | void;
  /** What the field holds, for people who cannot see where it sits. */
  label?: string;
  placeholder?: string;
  className?: string;
  inputClassName?: string;
  multiline?: boolean;
  rows?: number;
  disabled?: boolean;
  required?: boolean;
}

/** Text that turns into a field when you press it, and saves when you leave. */
export function EditableText({
  value,
  onSave,
  label,
  placeholder = 'add this',
  className = '',
  inputClassName = '',
  multiline = false,
  rows = 3,
  disabled = false,
  required = false,
}: EditableTextProps) {
  const [shown, setShown] = useShownValue(value);
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const fieldRef = useRef<HTMLInputElement & HTMLTextAreaElement>(null);
  const editing = draft !== null;

  useEffect(() => {
    const field = fieldRef.current;
    if (!editing || !field) return;
    field.focus();
    field.setSelectionRange(field.value.length, field.value.length);
  }, [editing]);

  const save = async () => {
    if (draft === null || saving) return;
    const next = draft.trim();
    if (next !== shown && (next || !required)) {
      setSaving(true);
      try {
        await onSave(next);
        setShown(next);
      } catch {
        return;
      } finally {
        setSaving(false);
      }
    }
    setDraft(null);
  };

  if (!editing) {
    return (
      <button
        type="button"
        onClick={() => setDraft(shown)}
        disabled={disabled}
        aria-label={label ? `${label}: ${shown || placeholder}` : undefined}
        className={`-my-2 max-w-full py-2 text-left break-words decoration-2 underline-offset-4 ${className} ${
          disabled ? 'cursor-default' : 'cursor-text hover:underline'
        } ${shown ? '' : 'text-sc-fg-muted underline'}`}
      >
        {shown || placeholder}
      </button>
    );
  }

  const field = {
    ref: fieldRef,
    value: draft,
    placeholder,
    disabled: saving,
    'aria-label': label ?? placeholder,
    onBlur: () => void save(),
    onChange: (event: { target: { value: string } }) => setDraft(event.target.value),
    onKeyDown: (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        setDraft(null);
      } else if (
        event.key === 'Enter' &&
        !event.nativeEvent.isComposing &&
        (!multiline || event.metaKey || event.ctrlKey)
      ) {
        event.preventDefault();
        void save();
      }
    },
    className: `${className} w-full border-b-3 border-transparent bg-sc-bg-highlight px-3 text-sc-fg-primary focus:border-sc-cyan focus:outline-none disabled:opacity-60 ${inputClassName}`,
  };

  return multiline ? (
    <textarea {...field} rows={rows} className={`${field.className} resize-y py-2`} />
  ) : (
    <input {...field} type="text" className={`${field.className} min-h-11`} />
  );
}
