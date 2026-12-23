'use client';

import { type FormEvent, type ReactNode, useEffect, useId, useState } from 'react';
import { Button } from '@/components/ui/button';
import { NavArrowDown } from '@/components/ui/icons';
import { Input, Label, Textarea } from '@/components/ui/input';
import { failureReason } from '@/lib/api/failure-reason';
import { sourcesApi } from '@/lib/api/sources';
import { CrawlLimitFields, DEFAULT_LIMITS } from './crawl-limits';
import { patternLines, siteAddress } from './source-words';
import type { NewSource } from './use-source-actions';

const PREVIEW_DELAY_MS = 500;

interface AddSourceFormProps {
  /** Rejects when the source was not added, and the form stays as it is. */
  onAdd: (source: NewSource) => Promise<void>;
}

/** One big field and its button. Whatever else there is waits behind "more". */
function AddressForm({
  label,
  hint,
  placeholder,
  value,
  onChange,
  error,
  submitting,
  onSubmit,
  children,
}: {
  label: string;
  hint: ReactNode;
  placeholder: string;
  value: string;
  onChange: (value: string) => void;
  error: string | null;
  submitting: boolean;
  onSubmit: () => void;
  children: ReactNode;
}) {
  const id = useId();
  const submit = (event: FormEvent) => {
    event.preventDefault();
    onSubmit();
  };

  return (
    <form onSubmit={submit} noValidate>
      <label htmlFor={id} className="mb-2 block text-lg font-semibold">
        {label}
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
          placeholder={placeholder}
          value={value}
          onChange={event => onChange(event.target.value)}
          className={`min-h-15 w-full min-w-0 flex-1 border-b-3 bg-sc-bg-highlight px-5 text-xl placeholder:text-sc-fg-muted focus:border-sc-cyan focus:outline-none ${
            error ? 'border-sc-red' : 'border-transparent'
          }`}
        />
        <Button type="submit" size="lg" loading={submitting} disabled={!value.trim() || submitting}>
          read it
        </Button>
      </div>
      <p
        id={`${id}-hint`}
        role={error ? 'alert' : undefined}
        className={`mt-2.5 min-h-6 ${error ? 'text-sc-red' : 'text-sc-fg-muted'}`}
      >
        {error ?? hint}
      </p>
      <details className="group mt-3">
        <summary className="flex min-h-11 w-fit cursor-pointer list-none items-center gap-2 text-lg font-semibold [&::-webkit-details-marker]:hidden">
          more
          <NavArrowDown
            aria-hidden="true"
            className="size-5 transition-transform duration-100 group-open:rotate-180"
          />
        </summary>
        <div className="mt-3 flex flex-col gap-6">{children}</div>
      </details>
    </form>
  );
}

function NameAndNote({
  name,
  placeholder,
  onName,
  note,
  onNote,
}: {
  name: string;
  placeholder: string;
  onName: (name: string) => void;
  note: string;
  onNote: (note: string) => void;
}) {
  const id = useId();
  return (
    <>
      <div>
        <Label htmlFor={`${id}-name`}>name</Label>
        <Input
          id={`${id}-name`}
          value={name}
          placeholder={placeholder}
          onChange={event => onName(event.target.value)}
        />
      </div>
      <div>
        <Label htmlFor={`${id}-note`}>what it is good for</Label>
        <Textarea
          id={`${id}-note`}
          rows={2}
          value={note}
          onChange={event => onNote(event.target.value)}
        />
      </div>
    </>
  );
}

/** The name a site gives itself, once its address has stopped changing. */
function useSuggestedName(address: string | null, wanted: boolean): string | null {
  const [found, setFound] = useState<{ address: string; name: string } | null>(null);

  useEffect(() => {
    if (!address || !wanted) return;
    let stale = false;
    const timer = setTimeout(async () => {
      const preview = await sourcesApi.preview(address).catch(() => null);
      if (!stale) setFound({ address, name: preview?.suggested_name ?? '' });
    }, PREVIEW_DELAY_MS);
    return () => {
      stale = true;
      clearTimeout(timer);
    };
  }, [address, wanted]);

  if (!address) return null;
  return (found?.address === address && found.name) || new URL(address).hostname;
}

function useSubmit(onAdd: AddSourceFormProps['onAdd']) {
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const submit = async (source: NewSource) => {
    setError(null);
    setSubmitting(true);
    try {
      await onAdd(source);
    } catch (cause) {
      setError(`That was not added. ${failureReason(cause)}`);
    } finally {
      setSubmitting(false);
    }
  };
  return { error, setError, submitting, submit };
}

export function AddSiteForm({ onAdd }: AddSourceFormProps) {
  const [typed, setTyped] = useState('');
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const [limits, setLimits] = useState(DEFAULT_LIMITS);
  const { error, setError, submitting, submit } = useSubmit(onAdd);
  const address = siteAddress(typed);
  const suggested = useSuggestedName(address, !name);

  return (
    <AddressForm
      label="address"
      placeholder="docs.example.com"
      hint={
        suggested
          ? `Sibyl will call it ${name.trim() || suggested}.`
          : 'Sibyl starts there and follows the links, up to 50 pages.'
      }
      value={typed}
      onChange={value => {
        setTyped(value);
        setError(null);
      }}
      error={error}
      submitting={submitting}
      onSubmit={() => {
        if (!address) {
          setError("That isn't an address Sibyl can open. It should look like docs.example.com.");
          return;
        }
        void submit({
          url: address,
          name: name.trim() || suggested || address,
          description: note.trim(),
          source_type: 'website',
          crawl_depth: limits.depth,
          crawl_patterns: patternLines(limits.only),
          exclude_patterns: patternLines(limits.skip),
        });
      }}
    >
      <NameAndNote
        name={name}
        placeholder={suggested ?? ''}
        onName={setName}
        note={note}
        onNote={setNote}
      />
      <CrawlLimitFields
        limits={limits}
        onChange={changes => setLimits(previous => ({ ...previous, ...changes }))}
      />
    </AddressForm>
  );
}

export function AddFolderForm({ onAdd }: AddSourceFormProps) {
  const [folder, setFolder] = useState('');
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const { error, setError, submitting, submit } = useSubmit(onAdd);
  const path = folder.trim();
  const suggested = path.split('/').filter(Boolean).pop() ?? '';

  return (
    <AddressForm
      label="folder"
      placeholder="/srv/notes"
      hint="Sibyl reads up to 50 markdown files in it. The folder has to be on the machine Sibyl runs on."
      value={folder}
      onChange={value => {
        setFolder(value);
        setError(null);
      }}
      error={error}
      submitting={submitting}
      onSubmit={() =>
        void submit({
          url: path.startsWith('file://') ? path : `file://${path}`,
          name: name.trim() || suggested || path,
          description: note.trim(),
          source_type: 'local',
        })
      }
    >
      <NameAndNote
        name={name}
        placeholder={suggested}
        onName={setName}
        note={note}
        onNote={setNote}
      />
    </AddressForm>
  );
}
