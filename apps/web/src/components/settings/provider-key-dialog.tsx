'use client';

import { type FormEvent, useState } from 'react';
import { SettingsField } from '@/components/settings/primitives';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';

/** Paste a provider's key. A key the provider turns down is not saved, and the dialog says why. */
export function ProviderKeyDialog({
  name,
  placeholder,
  replacing,
  onSave,
  onClose,
}: {
  name: string;
  placeholder: string;
  replacing: boolean;
  /** Resolves to what was wrong with the key, or null once it is saved. */
  onSave: (value: string) => Promise<string | null>;
  onClose: () => void;
}) {
  const [value, setValue] = useState('');
  const [visible, setVisible] = useState(false);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!value.trim()) return;
    setSaving(true);
    setProblem(await onSave(value.trim()));
    setSaving(false);
  };

  return (
    <Dialog open onOpenChange={open => !open && onClose()}>
      <DialogContent aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>
            {replacing ? `replace the ${name} key` : `add your ${name} key`}
          </DialogTitle>
        </DialogHeader>
        <form onSubmit={submit}>
          <SettingsField
            label={`${name} API key`}
            htmlFor="provider-key"
            hint="Every organization on this server uses it."
          >
            <Input
              id="provider-key"
              type={visible ? 'text' : 'password'}
              autoComplete="off"
              value={value}
              onChange={event => {
                setValue(event.target.value);
                setProblem(null);
              }}
              placeholder={placeholder}
              error={problem ?? undefined}
              autoFocus
            />
          </SettingsField>
          <div className="mt-5">
            <Checkbox
              checked={visible}
              onCheckedChange={checked => setVisible(checked === true)}
              label="show the key"
            />
          </div>
          <DialogFooter>
            <Button type="submit" disabled={!value.trim()} loading={saving}>
              save key
            </Button>
            <Button variant="ghost" onClick={onClose}>
              cancel
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
