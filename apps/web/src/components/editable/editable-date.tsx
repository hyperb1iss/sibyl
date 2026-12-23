'use client';

import * as Popover from '@radix-ui/react-popover';
import { useRef, useState } from 'react';
import { dayLabel, daysUntil, parseDay, toDayValue } from './day';
import { useShownValue } from './use-shown-value';

interface EditableDateProps {
  value: string | undefined;
  /** Reject to keep the old value. */
  onSave: (value: string | undefined) => Promise<void> | void;
  /** What the day is for, for people who cannot see where it sits. */
  label?: string;
  placeholder?: string;
  disabled?: boolean;
}

const SHORTCUTS = [
  { label: 'today', days: 0 },
  { label: 'tomorrow', days: 1 },
  { label: 'in a week', days: 7 },
];

const CHOICE =
  'min-h-11 flex-1 bg-sc-bg-highlight px-3 font-semibold whitespace-nowrap transition-colors duration-100 hover:bg-fill-magenta hover:text-fill-ink';

/** A day that opens a small picker when you press it. */
export function EditableDate({
  value,
  onSave,
  label = 'Date',
  placeholder = 'pick a day',
  disabled = false,
}: EditableDateProps) {
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [day, setDay] = useShownValue(value ?? '');
  const current = day ? toDayValue(parseDay(day)) : '';
  const [typed, setTyped] = useState(current);
  const byMouse = useRef(false);
  const shown = day ? dayLabel(day) : placeholder;

  const save = async (next: string | undefined) => {
    setSaving(true);
    try {
      await onSave(next);
      setDay(next ?? '');
      setOpen(false);
    } catch {
      // The caller says what went wrong; the picker stays open.
    } finally {
      setSaving(false);
    }
  };

  const saveTyped = () => {
    // Typing a year passes through 0002, 0020 and 0202 on the way.
    if (typed !== current && Number(typed.slice(0, 4)) >= 2000) void save(typed);
  };

  return (
    <Popover.Root
      open={open}
      onOpenChange={next => {
        if (next) setTyped(current);
        else saveTyped();
        setOpen(next);
      }}
    >
      <Popover.Trigger
        disabled={disabled || saving}
        aria-label={`${label}: ${shown}`}
        className={`-my-2 py-2 text-left decoration-2 underline-offset-4 hover:underline disabled:opacity-60 ${
          day ? (daysUntil(day) < 0 ? 'font-bold text-sc-red' : '') : 'text-sc-fg-muted underline'
        }`}
      >
        {shown}
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          align="start"
          sideOffset={4}
          collisionPadding={8}
          onEscapeKeyDown={event => {
            // Leaving with Escape drops what was typed, so it must not close the usual way.
            event.preventDefault();
            setOpen(false);
          }}
          className="z-50 flex w-88 max-w-[calc(100vw-1rem)] flex-col gap-1 bg-sc-bg-surface p-3"
        >
          <input
            type="date"
            aria-label={label}
            value={typed}
            // A click in the browser's calendar is a whole day. Every key and every turn of a
            // phone's wheel is only part of one, so those wait for Enter or for closing.
            onPointerDown={event => {
              byMouse.current = event.pointerType === 'mouse';
            }}
            onKeyDown={event => {
              byMouse.current = false;
              if (event.key === 'Enter') saveTyped();
            }}
            onChange={event => {
              setTyped(event.target.value);
              if (byMouse.current && event.target.value) void save(event.target.value);
            }}
            className="min-h-11 w-full border-b-3 border-transparent bg-sc-bg-highlight px-3 focus:border-sc-cyan focus:outline-none"
          />
          <div className="flex gap-1">
            {SHORTCUTS.map(shortcut => (
              <button
                key={shortcut.label}
                type="button"
                className={CHOICE}
                onClick={() => {
                  const date = new Date();
                  date.setDate(date.getDate() + shortcut.days);
                  void save(toDayValue(date));
                }}
              >
                {shortcut.label}
              </button>
            ))}
          </div>
          {day && (
            <button type="button" className={CHOICE} onClick={() => void save(undefined)}>
              no date
            </button>
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}
