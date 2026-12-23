'use client';

import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { countOf } from '@/components/home/home-format';
import { Button } from '@/components/ui/button';
import type { SynthesisDraftResponse, SynthesisPlanResponse } from '@/lib/api/memory';
import { useSynthesisDraft, useSynthesisPlan } from '@/lib/hooks/memory';
import { type KeepChoice, SynthesisDocument } from './synthesis-document';
import { type OutlineSection, SynthesisOutlineEditor } from './synthesis-outline-editor';
import { EMPTY_FORM, type SynthesisForm, SynthesisRequestForm } from './synthesis-request-form';
import { sourceIdsOf } from './synthesis-words';

type Step = 'ask' | 'outline' | 'read';

function textList(value: string): string[] {
  return value
    .split(/[\n,]/)
    .map(part => part.trim())
    .filter(Boolean);
}

function requestFrom(form: SynthesisForm) {
  return {
    goal: form.goal.trim(),
    output_type: form.outputType,
    audience: form.audience.trim() || null,
    depth: form.depth,
    seed_query: form.seedQuery.trim() || null,
    project: form.project || null,
    domain: form.domain.trim() || null,
    constraints: textList(form.constraints),
    max_sections: Number(form.maxSections) || undefined,
    include_neighborhoods: true,
  };
}

function sectionsFrom(plan: SynthesisPlanResponse): OutlineSection[] {
  return plan.outline.sections.map((section, index) => ({
    id: section.section_id,
    title: section.title,
    prompt: section.prompt,
    required: '',
    pack: plan.source_packs[index],
  }));
}

/** Asks for a document, shows its outline to agree on, then the document itself. */
export function SynthesisRunner() {
  const planMutation = useSynthesisPlan();
  const draftMutation = useSynthesisDraft();
  const [step, setStep] = useState<Step>('ask');
  const [form, setForm] = useState<SynthesisForm>(EMPTY_FORM);
  const [sections, setSections] = useState<OutlineSection[]>([]);
  const [draft, setDraft] = useState<SynthesisDraftResponse | null>(null);

  const top = useRef<HTMLDivElement>(null);
  const shownStep = useRef<Step>(step);
  useEffect(() => {
    if (shownStep.current === step) return;
    shownStep.current = step;
    // The next step takes this one's place, so reading starts at its top.
    top.current?.scrollIntoView?.({ block: 'start' });
    top.current?.focus({ preventScroll: true });
  }, [step]);

  const plan = async () => {
    try {
      setSections(sectionsFrom(await planMutation.mutateAsync(requestFrom(form))));
      setStep('outline');
    } catch {
      toast.error("Couldn't plan that. Try again.");
    }
  };

  const write = async (keep?: KeepChoice) => {
    try {
      const response = await draftMutation.mutateAsync({
        ...requestFrom(form),
        required_sections: sections.map(section => ({
          title: section.title.trim(),
          prompt: section.prompt,
          required_source_ids: textList(section.required),
        })),
        output_format: 'markdown',
        remember: Boolean(keep),
        ...(keep && {
          memory_scope: keep.readers.scope,
          scope_key: keep.readers.key.trim() || null,
          tags: keep.tags,
        }),
      });
      setDraft(response);
      setStep('read');
    } catch {
      toast.error(
        keep
          ? "Couldn't keep it. Check who can read it, then try again."
          : "Couldn't write that. Try again."
      );
    }
  };

  const startOver = () => {
    setForm(EMPTY_FORM);
    setSections([]);
    setDraft(null);
    setStep('ask');
  };

  const drawnOn = sourceIdsOf(sections.flatMap(({ pack }) => (pack ? [pack] : []))).length;
  const untitled = sections.some(section => !section.title.trim());

  return (
    <div ref={top} tabIndex={-1} className="scroll-mt-6 outline-none">
      {step === 'ask' && (
        <SynthesisRequestForm
          form={form}
          onChange={patch => setForm(current => ({ ...current, ...patch }))}
          onSubmit={() => void plan()}
          loading={planMutation.isPending}
        />
      )}

      {step === 'outline' && (
        <>
          <h1 className="text-display">
            {countOf(sections.length, 'section')},{' '}
            {drawnOn === 0
              ? 'nothing to go on.'
              : `from ${drawnOn === 1 ? 'one memory' : `${drawnOn} memories`}.`}
          </h1>
          <p className="mt-4 mb-8 max-w-[44em] text-lg text-sc-fg-muted">
            Change what you like, then have it written.
          </p>
          <SynthesisOutlineEditor sections={sections} onChange={setSections} />
          <div className="mt-8 flex flex-wrap gap-1">
            <Button
              size="lg"
              loading={draftMutation.isPending}
              disabled={untitled}
              onClick={() => void write()}
            >
              write it
            </Button>
            <Button size="lg" variant="secondary" onClick={() => setStep('ask')}>
              ask for something else
            </Button>
          </div>
        </>
      )}

      {step === 'read' && draft && (
        <>
          <div className="mb-6 flex flex-wrap gap-1">
            <Button variant="secondary" onClick={() => setStep('outline')}>
              change the outline
            </Button>
            <Button variant="secondary" onClick={startOver}>
              write another
            </Button>
          </div>
          <SynthesisDocument
            draft={draft}
            onKeep={choice => void write(choice)}
            keeping={draftMutation.isPending}
          />
        </>
      )}
    </div>
  );
}
