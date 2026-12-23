'use client';

import { useId } from 'react';
import { countOf } from '@/components/home/home-format';
import { Input, Label, Textarea } from '@/components/ui/input';
import type { SynthesisSourcePack } from '@/lib/api/memory';
import { getEntityFill } from '@/lib/constants/entities';
import { recordHref } from './memory-words';

const SHOWN = 6;

/** One section of the outline, with the memories it would draw on. */
export interface OutlineSection {
  id: string;
  title: string;
  prompt: string;
  /** Source IDs someone insists on, as typed. */
  required: string;
  pack: SynthesisSourcePack | undefined;
}

function SectionSources({ pack }: { pack: SynthesisSourcePack | undefined }) {
  if (!pack || pack.source_ids.length === 0) {
    return (
      <p className="bg-fill-yellow px-4.5 py-3 text-lg font-semibold text-fill-ink">
        Nothing in memory covers this yet.
      </p>
    );
  }
  const more = pack.source_ids.length - Math.min(pack.sources.length, SHOWN);
  return (
    <div>
      <h3 className="mb-2 font-semibold">
        {pack.source_ids.length === 1
          ? 'from one memory'
          : `from ${pack.source_ids.length} memories`}
      </h3>
      <ul>
        {pack.sources.slice(0, SHOWN).map(source => (
          <li key={source.id}>
            <a
              href={recordHref(source.id)}
              target="_blank"
              rel="noopener"
              className="flex min-h-11 items-center gap-3 py-1.5 text-lg leading-snug hover:underline hover:underline-offset-4"
            >
              <span
                aria-hidden="true"
                className={`hex w-4 shrink-0 ${getEntityFill(source.type)}`}
              />
              <span className="line-clamp-2">{source.name}</span>
              <span className="sr-only">(opens in a new tab)</span>
            </a>
          </li>
        ))}
      </ul>
      {more > 0 && <p className="mt-1 text-sc-fg-muted">and {countOf(more, 'other')}</p>}
    </div>
  );
}

/** The outline before anything is written: what each section says and what it stands on. */
export function SynthesisOutlineEditor({
  sections,
  onChange,
}: {
  sections: OutlineSection[];
  onChange: (sections: OutlineSection[]) => void;
}) {
  const id = useId();
  const update = (sectionId: string, patch: Partial<OutlineSection>) =>
    onChange(
      sections.map(section => (section.id === sectionId ? { ...section, ...patch } : section))
    );

  return (
    <ol className="flex flex-col gap-1">
      {sections.map((section, index) => (
        <li key={section.id} className="flex flex-col bg-sc-bg-elevated sm:flex-row">
          <span
            aria-hidden="true"
            className="shrink-0 bg-fill-violet px-5.5 py-1.5 text-3xl font-extrabold font-widest text-fill-ink sm:w-20 sm:px-0 sm:py-5 sm:text-center"
          >
            {index + 1}
          </span>
          <div className="grid min-w-0 flex-1 gap-x-10 gap-y-7 px-5.5 py-6 lg:grid-cols-2">
            <div className="flex flex-col gap-4">
              <div>
                <Label htmlFor={`${id}-${section.id}-title`}>section {index + 1}</Label>
                <Input
                  id={`${id}-${section.id}-title`}
                  value={section.title}
                  maxLength={200}
                  onChange={event => update(section.id, { title: event.target.value })}
                  className="text-lg font-semibold"
                />
              </div>
              <div>
                <Label htmlFor={`${id}-${section.id}-prompt`}>what it should say</Label>
                <Textarea
                  id={`${id}-${section.id}-prompt`}
                  value={section.prompt}
                  rows={2}
                  maxLength={2000}
                  onChange={event => update(section.id, { prompt: event.target.value })}
                />
              </div>
              {sections.length > 1 && (
                <button
                  type="button"
                  onClick={() => onChange(sections.filter(({ id }) => id !== section.id))}
                  className="min-h-11 self-start text-sc-fg-muted underline underline-offset-4 hover:text-sc-fg-primary"
                >
                  leave this section out
                </button>
              )}
            </div>
            <div className="flex min-w-0 flex-col gap-4">
              <SectionSources pack={section.pack} />
              <details>
                <summary className="flex min-h-11 cursor-pointer items-center text-sc-fg-muted underline underline-offset-4 hover:text-sc-fg-primary">
                  insist on certain sources
                </summary>
                <Label htmlFor={`${id}-${section.id}-required`}>
                  their IDs, with commas between
                </Label>
                <Input
                  id={`${id}-${section.id}-required`}
                  value={section.required}
                  onChange={event => update(section.id, { required: event.target.value })}
                />
              </details>
            </div>
          </div>
        </li>
      ))}
    </ol>
  );
}
