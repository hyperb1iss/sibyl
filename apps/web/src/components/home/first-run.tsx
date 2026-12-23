'use client';

import Link from 'next/link';
import { useState } from 'react';
import { ConnectAgentModal } from '@/components/dashboard';

interface Step {
  title: string;
  description: string;
  fill: string;
  /** Link target, or none for a step that acts on this page. */
  href?: string;
  action?: 'connect' | 'capture';
}

const PROVIDERS_STEP: Step = {
  title: 'Configure AI providers',
  description: 'Add an OpenAI, Anthropic or Gemini key so Sibyl can search and connect memories.',
  fill: 'bg-fill-amber',
  href: '/settings/admin/ai',
};

const STEPS: Step[] = [
  {
    title: 'Connect your tools',
    description: 'One line in your terminal, or hand it to your agent.',
    fill: 'bg-fill-cyan',
    action: 'connect',
  },
  {
    title: 'Add your first source',
    description: 'Point Sibyl at your docs, a wiki or a website.',
    fill: 'bg-fill-coral',
    href: '/sources',
  },
  {
    title: 'Save your first memory',
    description: 'Something you wish every agent on your team already knew.',
    fill: 'bg-fill-violet',
    action: 'capture',
  },
];

/** Home before there is anything to show: the few steps that fill it. */
export function FirstRun({
  onCapture,
  needsProviders,
}: {
  onCapture: () => void;
  /** Only an instance admin on a server with no ready model provider. */
  needsProviders: boolean;
}) {
  const [connectOpen, setConnectOpen] = useState(false);
  const steps = needsProviders ? [PROVIDERS_STEP, ...STEPS] : STEPS;
  const rowClass =
    'flex w-full items-stretch bg-sc-bg-elevated text-left transition-colors duration-100 hover:bg-sc-bg-surface';

  return (
    <div>
      <h1 className="text-display">
        nothing here
        <br />
        yet.
      </h1>
      <p className="mt-6 max-w-xl text-xl text-sc-fg-muted">
        Sibyl is running and its memory is empty. {steps.length === 4 ? 'Four' : 'Three'} steps and
        your whole team starts sharing one.
      </p>
      <ol className="mt-10 flex flex-col gap-1">
        {steps.map((step, index) => {
          const body = (
            <>
              <span
                aria-hidden="true"
                className={`flex w-20 shrink-0 items-center justify-center text-5xl font-extrabold font-widest text-fill-ink ${step.fill}`}
              >
                {index + 1}
              </span>
              <span className="min-w-0 px-6 py-5">
                <span className="block text-2xl font-bold font-wide">{step.title}</span>
                <span className="mt-1 block text-lg text-sc-fg-muted">{step.description}</span>
              </span>
            </>
          );
          return (
            <li key={step.title}>
              {step.href ? (
                <Link href={step.href} className={rowClass}>
                  {body}
                </Link>
              ) : (
                <button
                  type="button"
                  onClick={step.action === 'connect' ? () => setConnectOpen(true) : onCapture}
                  className={rowClass}
                >
                  {body}
                </button>
              )}
            </li>
          );
        })}
      </ol>
      <ConnectAgentModal open={connectOpen} onOpenChange={setConnectOpen} />
    </div>
  );
}
