'use client';

import { type FormEvent, useId } from 'react';
import { Button } from '@/components/ui/button';
import { Input, Label, Textarea } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { SynthesisDepth, SynthesisOutputType } from '@/lib/api/memory';
import { Disclosure } from './disclosure';
import { TEMPLATES } from './synthesis-templates';
import { DOCUMENT_KINDS } from './synthesis-words';
import { useProjectNames } from './use-people';

/** What someone asks for, as they typed it. */
export interface SynthesisForm {
  goal: string;
  audience: string;
  outputType: SynthesisOutputType;
  depth: SynthesisDepth;
  seedQuery: string;
  project: string;
  domain: string;
  constraints: string;
  maxSections: string;
}

export const EMPTY_FORM: SynthesisForm = {
  goal: '',
  audience: '',
  outputType: 'documentation',
  depth: 'standard',
  seedQuery: '',
  project: '',
  domain: '',
  constraints: '',
  maxSections: '5',
};

const LENGTHS: { value: SynthesisDepth; label: string }[] = [
  { value: 'brief', label: 'short' },
  { value: 'standard', label: 'normal' },
  { value: 'deep', label: 'long' },
];

const EVERY_PROJECT = 'every-project';

/** Asking for a document: what, for whom, and as little else as possible. */
export function SynthesisRequestForm({
  form,
  onChange,
  onSubmit,
  loading,
}: {
  form: SynthesisForm;
  onChange: (patch: Partial<SynthesisForm>) => void;
  onSubmit: () => void;
  loading: boolean;
}) {
  const id = useId();
  const projects = [...useProjectNames()].sort(([, a], [, b]) => a.localeCompare(b));

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    onSubmit();
  };

  return (
    <form onSubmit={submit}>
      <h1 className="text-display">what do you want written?</h1>
      <p className="mt-4 max-w-[44em] text-lg text-sc-fg-muted">
        Sibyl puts it together from what your team saved, and links every line to where it came
        from.
      </p>

      <Textarea
        aria-label="What do you want written?"
        value={form.goal}
        rows={3}
        maxLength={1000}
        onChange={event => onChange({ goal: event.target.value })}
        placeholder="how refunds work, from the order to the bank"
        className="mt-8 min-h-32 text-2xl leading-snug"
      />

      <fieldset className="mt-1">
        <legend className="sr-only">Or start from one of these</legend>
        <div className="grid grid-cols-2 gap-1 lg:grid-cols-4">
          {TEMPLATES.map(({ id: templateId, title, text, fill, ...request }) => {
            const chosen = form.goal === request.goal;
            return (
              <button
                key={templateId}
                type="button"
                aria-pressed={chosen}
                onClick={() => onChange(request)}
                className={`flex flex-col px-4.5 pt-4 pb-5 text-left text-fill-ink transition-colors duration-100 -outline-offset-3 ${
                  chosen ? 'bg-fill-magenta' : `${fill} hover:bg-fill-paper`
                }`}
              >
                <span className="text-xl leading-tight font-extrabold font-wide">{title}</span>
                <span className="mt-1.5 font-medium">{text}</span>
              </button>
            );
          })}
        </div>
      </fieldset>

      <div className="mt-10 grid gap-x-1 gap-y-5 sm:grid-cols-[2fr_1fr_1fr]">
        <div>
          <Label htmlFor={`${id}-audience`}>who is it for?</Label>
          <Input
            id={`${id}-audience`}
            value={form.audience}
            maxLength={500}
            onChange={event => onChange({ audience: event.target.value })}
            placeholder="a new engineer"
          />
        </div>
        <div>
          <Label htmlFor={`${id}-kind`}>what kind?</Label>
          <Select
            value={form.outputType}
            onValueChange={value => onChange({ outputType: value as SynthesisOutputType })}
          >
            <SelectTrigger id={`${id}-kind`}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {Object.entries(DOCUMENT_KINDS).map(([value, label]) => (
                <SelectItem key={value} value={value}>
                  {label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div>
          <Label htmlFor={`${id}-length`}>how long?</Label>
          <Select
            value={form.depth}
            onValueChange={value => onChange({ depth: value as SynthesisDepth })}
          >
            <SelectTrigger id={`${id}-length`}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {LENGTHS.map(({ value, label }) => (
                <SelectItem key={value} value={value}>
                  {label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>

      <div className="mt-8">
        <Disclosure label="more choices">
          <div className="grid gap-x-1 gap-y-5 sm:grid-cols-2">
            <div>
              <Label htmlFor={`${id}-seed`}>words to look for</Label>
              <Input
                id={`${id}-seed`}
                value={form.seedQuery}
                maxLength={1000}
                onChange={event => onChange({ seedQuery: event.target.value })}
                placeholder="refund, chargeback, settlement"
              />
            </div>
            <div>
              <Label htmlFor={`${id}-project`}>look in</Label>
              <Select
                value={form.project || EVERY_PROJECT}
                onValueChange={value => onChange({ project: value === EVERY_PROJECT ? '' : value })}
              >
                <SelectTrigger id={`${id}-project`}>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={EVERY_PROJECT}>everything you can read</SelectItem>
                  {projects.map(([projectId, name]) => (
                    <SelectItem key={projectId} value={projectId}>
                      {name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label htmlFor={`${id}-domain`}>about one area only</Label>
              <Input
                id={`${id}-domain`}
                value={form.domain}
                maxLength={200}
                onChange={event => onChange({ domain: event.target.value })}
                placeholder="billing"
              />
            </div>
            <div>
              <Label htmlFor={`${id}-sections`}>sections, at most</Label>
              <Input
                id={`${id}-sections`}
                type="number"
                min={1}
                max={12}
                value={form.maxSections}
                onChange={event => onChange({ maxSections: event.target.value })}
              />
            </div>
            <div className="sm:col-span-2">
              <Label htmlFor={`${id}-rules`}>rules to follow, one per line</Label>
              <Textarea
                id={`${id}-rules`}
                rows={3}
                value={form.constraints}
                onChange={event => onChange({ constraints: event.target.value })}
                placeholder="lead with the recommendation"
              />
            </div>
          </div>
        </Disclosure>
      </div>

      <Button
        type="submit"
        size="lg"
        className="mt-8"
        loading={loading}
        disabled={!form.goal.trim()}
      >
        plan it
      </Button>
    </form>
  );
}
