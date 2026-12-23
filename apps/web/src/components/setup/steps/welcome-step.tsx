'use client';

import { ENTRY_BUTTON, EntryHeading } from '@/components/entry/entry-parts';

interface WelcomeStepProps {
  onNext: () => void;
  needsKeys: boolean;
  /** Model providers the server already configured, so no keys are needed. */
  configuredProviders?: string[];
}

const KEYS = { title: 'add your model keys', fill: 'bg-fill-amber' };
const REST = [
  { title: 'make your account', fill: 'bg-fill-coral' },
  { title: 'connect your tools', fill: 'bg-fill-cyan' },
];

export function WelcomeStep({ onNext, needsKeys, configuredProviders = [] }: WelcomeStepProps) {
  const steps = needsKeys ? [KEYS, ...REST] : REST;
  return (
    <>
      <EntryHeading lead="This server is new. Set it up once and everything your team and its agents learn lands in one shared memory.">
        you're first.
      </EntryHeading>
      <ol className="mb-9 flex flex-col gap-1">
        {steps.map((step, index) => (
          <li key={step.title} className="flex items-stretch bg-sc-bg-elevated">
            <span
              aria-hidden="true"
              className={`flex w-18 shrink-0 items-center justify-center text-4xl font-extrabold font-widest text-fill-ink ${step.fill}`}
            >
              {index + 1}
            </span>
            <span className="px-6 py-5 text-2xl font-bold font-wide">{step.title}</span>
          </li>
        ))}
      </ol>
      {configuredProviders.length > 0 && (
        <p className="mb-9 text-lg text-sc-fg-muted">
          Models are ready through{' '}
          <span className="font-semibold text-sc-fg-primary">
            {configuredProviders.map(providerName).join(', ')}
          </span>
          , so there are no keys to add.
        </p>
      )}
      <button type="button" onClick={onNext} className={ENTRY_BUTTON}>
        get started
      </button>
    </>
  );
}

const PROVIDER_NAMES: Record<string, string> = {
  anthropic: 'Anthropic',
  bedrock: 'Amazon Bedrock',
  gemini: 'Gemini',
  openai: 'OpenAI',
};

function providerName(provider: string): string {
  return PROVIDER_NAMES[provider] ?? provider;
}
