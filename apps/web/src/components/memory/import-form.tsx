'use client';

import { type FormEvent, useId, useState } from 'react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Input, Label } from '@/components/ui/input';
import type { SourceImportStatusResponse } from '@/lib/api/memory';
import { useSourceImportAdapters, useStartSourceImport } from '@/lib/hooks/memory';
import { Disclosure } from './disclosure';
import { importKinds, refusalFor } from './import-kinds';
import { ONLY_ME, type Readers, ReadersField, readersKnown } from './readers-field';

const MOST_AT_ONCE = 1000;

function batchSizeFrom(value: string): number | undefined {
  const parsed = Number.parseInt(value, 10);
  return Number.isFinite(parsed) && parsed > 0 ? Math.min(parsed, MOST_AT_ONCE) : undefined;
}

/** Bringing in a mailbox or archive: what it is, where it is and who may read it. */
export function ImportForm({
  onStarted,
}: {
  onStarted: (status: SourceImportStatusResponse) => void;
}) {
  const id = useId();
  const adapters = useSourceImportAdapters();
  const startImport = useStartSourceImport();
  const kinds = importKinds(adapters.data?.adapters ?? []);

  const [picked, setPicked] = useState<string | null>(null);
  const [place, setPlace] = useState('');
  const [readers, setReaders] = useState<Readers>(ONLY_ME);
  const [agreed, setAgreed] = useState(false);
  const [batchSize, setBatchSize] = useState('100');

  const name = picked ?? kinds[0]?.name ?? 'mbox';
  const kind = kinds.find(candidate => candidate.name === name);
  const shared = readers.scope !== 'private';
  const ready = place.trim() !== '' && readersKnown(readers) && (!shared || agreed);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    try {
      onStarted(
        await startImport.mutateAsync({
          source_uri: place.trim(),
          adapter_name: name.trim() || undefined,
          target_memory_scope: readers.scope,
          target_scope_key: readers.key.trim() || null,
          batch_size: batchSizeFrom(batchSize),
          promotion_preview_approved: shared && agreed,
        })
      );
    } catch (error) {
      toast.error(refusalFor(error));
    }
  };

  return (
    <form onSubmit={submit}>
      <h1 className="text-display">bring in what you have.</h1>
      <p className="mt-4 mb-8 max-w-[44em] text-lg text-sc-fg-muted">
        Old mail, agent sessions and documents become notes that agents can recall.
      </p>

      {kinds.length > 0 ? (
        <fieldset disabled={startImport.isPending}>
          <legend className="sr-only">What is it?</legend>
          <div className="grid grid-cols-2 gap-1 lg:grid-cols-4">
            {kinds.map(option => {
              const checked = option.name === name;
              return (
                <label
                  key={option.name}
                  className={`flex min-h-24 cursor-pointer flex-col px-4.5 pt-4 pb-5 text-fill-ink transition-colors duration-100 has-focus-visible:outline-3 has-focus-visible:-outline-offset-3 has-focus-visible:outline-fill-ink ${
                    checked ? 'bg-fill-magenta' : `${option.fill} hover:bg-fill-paper`
                  }`}
                >
                  <input
                    type="radio"
                    name={`${id}-kind`}
                    value={option.name}
                    checked={checked}
                    onChange={() => setPicked(option.name)}
                    className="sr-only"
                  />
                  <span className="text-xl leading-tight font-extrabold font-wide">
                    {option.title}
                  </span>
                  {option.text && <span className="mt-1.5 font-medium">{option.text}</span>}
                </label>
              );
            })}
          </div>
        </fieldset>
      ) : (
        !adapters.isLoading && (
          <div className="max-w-3xl">
            <Label htmlFor={`${id}-kind`}>what is it?</Label>
            <Input
              id={`${id}-kind`}
              value={name}
              onChange={event => setPicked(event.target.value)}
              placeholder="mbox"
            />
          </div>
        )
      )}

      <div className="mt-10 flex flex-col gap-6">
        <div>
          <Label htmlFor={`${id}-place`}>where is it?</Label>
          <Input
            id={`${id}-place`}
            value={place}
            onChange={event => setPlace(event.target.value)}
            placeholder={kind?.example}
            aria-describedby={`${id}-place-hint`}
            autoComplete="off"
            spellCheck={false}
            className="min-h-13 text-lg"
          />
          <p id={`${id}-place-hint`} className="mt-2 text-sc-fg-muted">
            {kind?.remote
              ? 'The address of the mailbox, without a password in it.'
              : 'A path on the machine Sibyl runs on, inside its import folder.'}
          </p>
        </div>
        <ReadersField
          value={readers}
          onChange={next => {
            setReaders(next);
            setAgreed(false);
          }}
          scopes={['private', 'project', 'team', 'delegated']}
        />
        {shared && (
          <Checkbox
            checked={agreed}
            onCheckedChange={checked => setAgreed(checked === true)}
            label="Let them read everything in it"
            description="Old mail holds private things. This can't be taken back once someone has read it."
          />
        )}
        <Disclosure label="more choices">
          <div className="max-w-xs">
            <Label htmlFor={`${id}-batch`}>how many to read at a time</Label>
            <Input
              id={`${id}-batch`}
              type="number"
              min={1}
              max={MOST_AT_ONCE}
              step={1}
              value={batchSize}
              onChange={event => setBatchSize(event.target.value)}
            />
          </div>
        </Disclosure>
      </div>

      <Button
        type="submit"
        size="lg"
        className="mt-8"
        loading={startImport.isPending}
        disabled={!ready}
      >
        bring it in
      </Button>
    </form>
  );
}
