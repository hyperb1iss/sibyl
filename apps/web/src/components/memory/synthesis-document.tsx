'use client';

import Link from 'next/link';
import { type FormEvent, useId, useState } from 'react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Input, Label } from '@/components/ui/input';
import { Markdown } from '@/components/ui/markdown';
import type { SynthesisDraftResponse } from '@/lib/api/memory';
import { ARTICLE_INSET, Disclosure, Facts } from './disclosure';
import { ONLY_ME, type Readers, ReadersField, readersKnown } from './readers-field';
import {
  DOCUMENT_KINDS,
  forReading,
  gapSentences,
  leftOutSentences,
  privateSourceCount,
  sourceIdsOf,
} from './synthesis-words';

/** How a document is kept: who can read it, and the tags to find it by. */
export interface KeepChoice {
  readers: Readers;
  tags: string[];
}

function KeepIt({
  privateSources,
  onKeep,
  loading,
}: {
  privateSources: number;
  onKeep: (choice: KeepChoice) => void;
  loading: boolean;
}) {
  const id = useId();
  const [readers, setReaders] = useState<Readers>(ONLY_ME);
  const [tags, setTags] = useState('synthesis');

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    onKeep({
      readers,
      tags: tags
        .split(/[\n,]/)
        .map(tag => tag.trim())
        .filter(Boolean),
    });
  };

  return (
    <section aria-labelledby={`${id}-heading`}>
      <h2 id={`${id}-heading`} className="text-title">
        keep it in memory
      </h2>
      <p className="mt-2 mb-6 text-lg text-sc-fg-muted">
        Agents can then recall it like anything else your team saved.
      </p>
      <form onSubmit={submit} className="flex max-w-3xl flex-col items-start gap-5">
        <div className="w-full">
          <ReadersField
            value={readers}
            onChange={setReaders}
            scopes={['private', 'project', 'delegated']}
          />
        </div>
        <div className="w-full">
          <Label htmlFor={`${id}-tags`}>tags, with commas between</Label>
          <Input id={`${id}-tags`} value={tags} onChange={event => setTags(event.target.value)} />
        </div>
        {readers.scope !== 'private' && privateSources > 0 && (
          <p
            role="status"
            className="w-full bg-fill-yellow px-5.5 py-4 text-lg font-semibold text-fill-ink"
          >
            It quotes {privateSources === 1 ? 'a note' : 'notes'} only you can read. Whoever reads
            this will see those words.
          </p>
        )}
        <Button type="submit" loading={loading} disabled={!readersKnown(readers)}>
          keep it
        </Button>
      </form>
    </section>
  );
}

/** The finished document, set for reading, with what it is missing and a way to keep it. */
export function SynthesisDocument({
  draft,
  onKeep,
  keeping,
}: {
  draft: SynthesisDraftResponse;
  onKeep: (choice: KeepChoice) => void;
  keeping: boolean;
}) {
  const { artifact, outline, source_packs: packs } = draft;
  const sources = sourceIdsOf(packs).length || artifact.source_ids.length;
  const missing = [...gapSentences(artifact.verification.gaps), ...leftOutSentences(packs)];
  const keptId = artifact.remembered_source_id ?? artifact.remembered_memory_id;

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(artifact.markdown);
      toast.success('Copied');
    } catch {
      toast.error("Your browser didn't allow copying.");
    }
  };

  return (
    <div className="flex flex-col gap-16">
      <article className="flex flex-col gap-1">
        <div className={`bg-fill-violet pt-8 pb-9 text-fill-ink ${ARTICLE_INSET}`}>
          <p className="text-lg font-semibold">
            {outline.output_type === 'custom' ? 'document' : DOCUMENT_KINDS[outline.output_type]}
            {outline.audience && ` for ${outline.audience}`}
          </p>
          <h1 className="mt-6 max-w-[20em] text-[clamp(1.75rem,4vw,3.5rem)] leading-[1.02] font-extrabold font-wide break-words">
            {artifact.title}
          </h1>
          <div className="mt-8 flex flex-wrap items-center gap-x-8 gap-y-4">
            <button
              type="button"
              onClick={() => void copy()}
              className="inline-flex min-h-12 items-center bg-fill-ink px-5.5 font-semibold text-fill-paper transition-colors duration-100 hover:bg-fill-slate"
            >
              copy it
            </button>
            <p className="text-lg font-semibold">
              {sources === 1 ? 'built from one memory' : `built from ${sources} memories`}
            </p>
          </div>
        </div>
        <div className={`bg-sc-bg-elevated py-9 text-lg ${ARTICLE_INSET}`}>
          <div className="max-w-[44em]">
            <Markdown content={forReading(artifact.markdown, packs)} />
          </div>
        </div>
        {missing.length > 0 && (
          <div className={`bg-fill-yellow py-6 text-lg text-fill-ink ${ARTICLE_INSET}`}>
            <h2 className="text-xl font-bold font-wide">what isn't in it</h2>
            <ul className="mt-2 flex flex-col gap-1 font-medium">
              {missing.map(sentence => (
                <li key={sentence} className="[overflow-wrap:anywhere]">
                  {sentence}
                </li>
              ))}
            </ul>
          </div>
        )}
        <Disclosure label="details" inset={ARTICLE_INSET}>
          <Facts
            rows={[
              { label: 'document ID', value: artifact.artifact_id, mono: true },
              { label: 'run ID', value: draft.run_id, mono: true },
              { label: 'checked', value: draft.status },
              { label: 'fingerprint', value: artifact.generated_text_hash, mono: true },
              { label: 'sources', value: artifact.source_ids.join(', '), mono: true },
            ]}
          />
        </Disclosure>
      </article>

      {keptId ? (
        <p
          role="status"
          className="flex flex-wrap items-center gap-x-6 gap-y-2 bg-fill-green px-5.5 py-5 text-xl font-bold font-wide text-fill-ink"
        >
          kept. agents can recall it now.
          <Link
            href={`/memory/sources/${encodeURIComponent(keptId)}`}
            className="text-lg font-semibold underline underline-offset-4"
          >
            see it in memory
          </Link>
        </p>
      ) : (
        <KeepIt privateSources={privateSourceCount(packs)} onKeep={onKeep} loading={keeping} />
      )}
    </div>
  );
}
