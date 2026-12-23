'use client';

import { type ReactNode, useState } from 'react';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { useShownValue } from './use-shown-value';

interface Option {
  value: string;
  label: string;
}

interface EditableSelectProps {
  value: string;
  options: Option[];
  /** Reject to keep the old value. */
  onSave: (value: string) => Promise<void> | void;
  /** What is being chosen, for people who cannot see where it sits. */
  label?: string;
  renderValue?: (option: Option | undefined) => ReactNode;
  disabled?: boolean;
  align?: 'start' | 'center' | 'end';
}

/** A value that opens its choices when you press it. */
export function EditableSelect({
  value,
  options,
  onSave,
  label,
  renderValue,
  disabled = false,
  align = 'start',
}: EditableSelectProps) {
  const [shown, setShown] = useShownValue(value);
  const [saving, setSaving] = useState(false);
  const current = options.find(option => option.value === shown);

  const choose = async (next: string) => {
    if (next === shown) return;
    setSaving(true);
    try {
      await onSave(next);
      setShown(next);
    } catch {
      // The caller says what went wrong; the old value stays.
    } finally {
      setSaving(false);
    }
  };

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        disabled={disabled || saving}
        aria-label={label ? `${label}: ${current?.label ?? shown}` : undefined}
        className="-my-2 max-w-full py-2 text-left decoration-2 underline-offset-4 hover:underline disabled:cursor-default disabled:opacity-60"
      >
        {renderValue ? renderValue(current) : (current?.label ?? shown)}
      </DropdownMenuTrigger>
      <DropdownMenuContent align={align} className="max-h-80 max-w-80 overflow-y-auto">
        <DropdownMenuRadioGroup value={shown} onValueChange={next => void choose(next)}>
          {options.map(option => (
            <DropdownMenuRadioItem key={option.value} value={option.value}>
              {option.label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
