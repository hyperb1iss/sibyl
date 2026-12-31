'use client';

import { type FormEvent, useId, useState } from 'react';
import { Button } from '@/components/ui/button';
import { NavArrowDown } from '@/components/ui/icons';
import { Input, Label, Textarea } from '@/components/ui/input';
import { failureReason } from '@/lib/api/failure-reason';
import type { NewSource } from './use-source-actions';

interface AddSourceFormProps {
  /** Rejects when the source was not added, and the form stays as it is. */
  onAdd: (source: NewSource) => Promise<void>;
}

/** One big field and its button. The name and the note wait behind "more". */
export function AddFolderForm({ onAdd }: AddSourceFormProps) {
  const id = useId();
  const [folder, setFolder] = useState('');
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const path = folder.trim();
  const suggested = path.split('/').filter(Boolean).pop() ?? '';

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await onAdd({
        url: path.startsWith('file://') ? path : `file://${path}`,
        name: name.trim() || suggested || path,
        description: note.trim(),
      });
    } catch (cause) {
      setError(`That was not added. ${failureReason(cause)}`);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form onSubmit={submit} noValidate>
      <label htmlFor={id} className="mb-2 block text-lg font-semibold">
        folder
      </label>
      <div className="flex gap-1 max-sm:flex-col">
        <input
          id={id}
          type="text"
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          aria-invalid={error ? true : undefined}
          aria-describedby={`${id}-hint`}
          placeholder="/srv/notes"
          value={folder}
          onChange={event => {
            setFolder(event.target.value);
            setError(null);
          }}
          className={`min-h-15 w-full min-w-0 flex-1 border-b-3 bg-sc-bg-highlight px-5 text-xl placeholder:text-sc-fg-muted focus:border-sc-cyan focus:outline-none ${
            error ? 'border-sc-red' : 'border-transparent'
          }`}
        />
        <Button type="submit" size="lg" loading={submitting} disabled={!path || submitting}>
          read it
        </Button>
      </div>
      <p
        id={`${id}-hint`}
        role={error ? 'alert' : undefined}
        className={`mt-2.5 min-h-6 ${error ? 'text-sc-red' : 'text-sc-fg-muted'}`}
      >
        {error ??
          'Sibyl reads every Markdown file in it. The folder has to be on the machine Sibyl runs on.'}
      </p>
      <details className="group mt-3">
        <summary className="flex min-h-11 w-fit cursor-pointer list-none items-center gap-2 text-lg font-semibold [&::-webkit-details-marker]:hidden">
          more
          <NavArrowDown
            aria-hidden="true"
            className="size-5 transition-transform duration-100 group-open:rotate-180"
          />
        </summary>
        <div className="mt-3 flex flex-col gap-6">
          <div>
            <Label htmlFor={`${id}-name`}>name</Label>
            <Input
              id={`${id}-name`}
              value={name}
              placeholder={suggested}
              onChange={event => setName(event.target.value)}
            />
          </div>
          <div>
            <Label htmlFor={`${id}-note`}>what it is good for</Label>
            <Textarea
              id={`${id}-note`}
              rows={2}
              value={note}
              onChange={event => setNote(event.target.value)}
            />
          </div>
        </div>
      </details>
    </form>
  );
}
