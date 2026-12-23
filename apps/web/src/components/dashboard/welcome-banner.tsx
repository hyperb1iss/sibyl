'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { ConnectAgentModal } from '@/components/dashboard/connect-agent-modal';
import { countOf } from '@/components/home/home-format';
import { Check } from '@/components/ui/icons';
import { useSetupStatus } from '@/lib/hooks/admin';
import { useMe, useOnboardingProgress } from '@/lib/hooks/auth';

/** Minimum entities before automatically hiding the welcome banner */
const WELCOME_BANNER_ENTITY_THRESHOLD = 10;

/** localStorage key for banner dismissal state */
const BANNER_DISMISSED_KEY = 'sibyl:welcome-banner-dismissed';

interface WelcomeBannerProps {
  totalEntities: number;
  onDismiss?: () => void;
}

export function WelcomeBanner({ totalEntities, onDismiss }: WelcomeBannerProps) {
  const [isDismissed, setIsDismissed] = useState(false);
  const [mounted, setMounted] = useState(false);
  const [showConnectModal, setShowConnectModal] = useState(false);
  const { data: setupStatus } = useSetupStatus({ validateKeys: false });
  const { data: me } = useMe();
  const { checklist, markConnectedAgent, markAddedSource, markTriedSearch } =
    useOnboardingProgress();

  // Load dismissal state from localStorage on mount
  useEffect(() => {
    setMounted(true);
    const dismissed = localStorage.getItem(BANNER_DISMISSED_KEY);
    if (dismissed === 'true') {
      setIsDismissed(true);
    }
  }, []);

  // Don't show if dismissed or user has sufficient entities
  if (isDismissed || totalEntities > WELCOME_BANNER_ENTITY_THRESHOLD) {
    return null;
  }

  const handleDismiss = () => {
    setIsDismissed(true);
    localStorage.setItem(BANNER_DISMISSED_KEY, 'true');
    onDismiss?.();
  };

  // The server decides readiness for every plane, Bedrock included. Server
  // rendering never has the status, so this waits for the client, and only an
  // admin can do anything about it.
  const needsProviders =
    mounted &&
    setupStatus !== undefined &&
    !setupStatus.providers_configured &&
    me?.user.is_admin === true;

  const steps: BannerStep[] = [
    {
      title: 'connect your tools',
      description: 'One line in your terminal, or hand it to your agent.',
      fill: 'bg-fill-cyan',
      done: checklist.connected_agent === true,
      onChoose: () => {
        setShowConnectModal(true);
        markConnectedAgent();
      },
    },
    {
      title: 'add a source',
      description: 'Point Sibyl at your docs, a wiki or a website.',
      fill: 'bg-fill-coral',
      href: '/sources',
      done: checklist.added_source === true,
      onChoose: markAddedSource,
    },
    {
      title: 'ask it something',
      description: 'Search by meaning across everything your team saved.',
      fill: 'bg-fill-violet',
      href: '/search',
      done: checklist.tried_search === true,
      onChoose: markTriedSearch,
    },
  ];
  if (needsProviders) {
    steps.unshift({
      title: 'set up AI models',
      description: 'Add a key so Sibyl can search and connect memories.',
      fill: 'bg-fill-amber',
      href: '/settings/admin/ai',
      done: false,
    });
  }
  const left = steps.filter(step => !step.done).length;

  return (
    <>
      {left > 0 && (
        <section aria-labelledby="welcome-heading" className="mt-14">
          <div className="mb-4 flex flex-wrap items-baseline justify-between gap-x-8">
            <h2 id="welcome-heading" className="text-title">
              {countOf(left, 'thing')} left to set up.
            </h2>
            <button
              type="button"
              onClick={handleDismiss}
              className="min-h-11 text-lg text-sc-fg-muted underline underline-offset-4 hover:text-sc-fg-primary"
            >
              hide this
            </button>
          </div>
          <ol className={`grid gap-1 ${steps.length === 4 ? 'md:grid-cols-2' : 'lg:grid-cols-3'}`}>
            {steps.map((step, index) => (
              <li key={step.title}>
                <BannerRow step={step} number={index + 1} />
              </li>
            ))}
          </ol>
        </section>
      )}
      <ConnectAgentModal open={showConnectModal} onOpenChange={setShowConnectModal} />
    </>
  );
}

interface BannerStep {
  title: string;
  description: string;
  fill: string;
  done: boolean;
  /** Where it leads, or none for a step that opens on this page. */
  href?: string;
  onChoose?: () => void;
}

function BannerRow({ step, number }: { step: BannerStep; number: number }) {
  const className =
    'flex h-full w-full items-stretch bg-sc-bg-elevated text-left transition-colors duration-100 hover:bg-sc-bg-surface';
  const body = (
    <>
      <span
        aria-hidden="true"
        className={`flex w-16 shrink-0 items-center justify-center text-4xl font-extrabold font-widest ${
          step.done ? 'bg-sc-bg-surface text-sc-green' : `text-fill-ink ${step.fill}`
        }`}
      >
        {step.done ? <Check width={30} height={30} strokeWidth={3} /> : number}
      </span>
      <span className="min-w-0 px-5 py-4">
        <span className="block text-xl font-bold font-wide">
          {step.title}
          {step.done && <span className="sr-only">, done</span>}
        </span>
        <span className="mt-0.5 block text-sc-fg-muted">{step.description}</span>
      </span>
    </>
  );
  return step.href ? (
    <Link href={step.href} onClick={step.onChoose} className={className}>
      {body}
    </Link>
  ) : (
    <button type="button" onClick={step.onChoose} className={className}>
      {body}
    </button>
  );
}
