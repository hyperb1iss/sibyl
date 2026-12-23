'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { ConnectAgentModal } from '@/components/dashboard/connect-agent-modal';
import { ArrowRight, BookOpen, Check, Network, Search, Xmark } from '@/components/ui/icons';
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

  const isNewUser = totalEntities === 0;
  // The server decides readiness for every plane, Bedrock included.
  // Server rendering never has the status, so the pill waits for the client, and
  // "needs setup" is only worth showing to an admin who can act on it.
  const modelsReady = setupStatus?.providers_configured === true;
  const showModels =
    mounted && setupStatus !== undefined && (modelsReady || me?.user.is_admin === true);

  return (
    <div className="relative bg-sc-bg-elevated rounded-xl sm:rounded-xl p-4 sm:p-6 mb-4 sm:mb-6 animate-fade-in overflow-hidden">
      {/* Background glow effect */}
      <div className="absolute -top-20 -right-20 w-40 h-40 bg-sc-bg-highlight rounded-full blur-3xl" />
      <div className="absolute -bottom-10 -left-10 w-32 h-32 bg-sc-bg-highlight rounded-full blur-2xl" />

      {/* Dismiss button */}
      <button
        type="button"
        onClick={handleDismiss}
        className="absolute top-3 right-3 p-1.5 rounded-lg text-sc-fg-subtle hover:text-sc-fg-primary hover:bg-sc-bg-surface transition-colors duration-200"
        aria-label="Dismiss welcome banner"
      >
        <Xmark width={16} height={16} />
      </button>

      <div className="relative">
        {/* Header */}
        <div className="flex items-center gap-3 mb-4">
          <div className="w-10 h-10 sm:w-12 sm:h-12 rounded-xl bg-fill-violet text-fill-ink flex items-center justify-center">
            <Network width={20} height={20} className="text-fill-ink sm:w-6 sm:h-6" />
          </div>
          <div>
            <h2 className="text-lg sm:text-xl font-bold text-sc-fg-primary">
              {isNewUser ? 'Welcome to Sibyl!' : 'Getting Started'}
            </h2>
            <p className="text-xs sm:text-sm text-sc-fg-muted">
              {isNewUser
                ? 'Your memory is ready. Connect your tools, then capture and search.'
                : `You have ${totalEntities} entities. Sibyl stays strongest when the capture and review loop keeps moving.`}
            </p>
          </div>
        </div>

        {/* Getting Started Steps */}
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 sm:gap-4 mb-4">
          {/* Step 1: Connect an agent */}
          <ChecklistStep
            step={1}
            title="Connect your tools"
            description="One line in your terminal, or hand it to your agent."
            color="purple"
            isComplete={checklist.connected_agent}
            action={
              <button
                type="button"
                onClick={() => {
                  setShowConnectModal(true);
                  markConnectedAgent();
                }}
                className="w-full flex items-center justify-center gap-2 px-3 py-2 rounded-lg bg-fill-magenta text-xs font-medium text-fill-ink transition-colors duration-200"
              >
                {checklist.connected_agent ? (
                  <>
                    <Check width={14} height={14} />
                    Connected
                  </>
                ) : (
                  <>
                    <ArrowRight width={14} height={14} />
                    Connect
                  </>
                )}
              </button>
            }
          />

          {/* Step 2: Add a Source */}
          <ChecklistStep
            step={2}
            title="Add Documentation"
            description="Import docs, wikis, or websites to build your knowledge base."
            color="cyan"
            isComplete={checklist.added_source}
            action={
              <Link
                href="/sources"
                onClick={() => markAddedSource()}
                className="w-full flex items-center justify-center gap-2 px-3 py-2 rounded-lg bg-fill-cyan text-xs font-medium text-fill-ink transition-colors duration-200"
              >
                {checklist.added_source ? (
                  <>
                    <Check width={14} height={14} />
                    Added
                  </>
                ) : (
                  <>
                    <BookOpen width={14} height={14} />
                    Add Source
                  </>
                )}
              </Link>
            }
          />

          {/* Step 3: Search & Explore */}
          <ChecklistStep
            step={3}
            title="Search & Explore"
            description="Semantic search finds answers across your entire knowledge base."
            color="coral"
            isComplete={checklist.tried_search}
            action={
              <Link
                href="/search"
                onClick={() => markTriedSearch()}
                className="w-full flex items-center justify-center gap-2 px-3 py-2 rounded-lg bg-fill-coral text-xs font-medium text-fill-ink transition-colors duration-200"
              >
                {checklist.tried_search ? (
                  <>
                    <Check width={14} height={14} />
                    Done
                  </>
                ) : (
                  <>
                    <Search width={14} height={14} />
                    Try Search
                  </>
                )}
              </Link>
            }
          />
        </div>

        {/* Status indicators */}
        <div className="flex flex-wrap items-center gap-3 text-xs">
          {showModels && (
            <div className="flex items-center gap-1.5">
              <div
                className={`w-2 h-2 rounded-full ${modelsReady ? 'bg-sc-green' : 'bg-sc-fg-subtle'}`}
              />
              <span className="text-sc-fg-muted">
                {modelsReady ? 'Models ready' : 'Models need setup'}
              </span>
            </div>
          )}
          <Link
            href="/graph"
            className="flex items-center gap-1.5 rounded text-sc-violet hover:text-sc-fg-primary transition-colors duration-200"
          >
            <Network width={12} height={12} />
            <span>View Graph</span>
            <ArrowRight width={12} height={12} />
          </Link>
        </div>
      </div>

      {/* Agent connection modal */}
      <ConnectAgentModal open={showConnectModal} onOpenChange={setShowConnectModal} />
    </div>
  );
}

/** Step indicator with completion state */
function ChecklistStep({
  step,
  title,
  description,
  color,
  isComplete,
  action,
}: {
  step: number;
  title: string;
  description: string;
  color: 'purple' | 'cyan' | 'coral';
  isComplete?: boolean;
  action: React.ReactNode;
}) {
  const colorClasses = {
    purple: 'bg-fill-magenta text-fill-ink',
    cyan: 'bg-fill-cyan text-fill-ink',
    coral: 'bg-fill-coral text-fill-ink',
  };

  return (
    <div className="bg-sc-bg-base/60 rounded-lg p-3 sm:p-4">
      <div className="flex items-center gap-2 mb-2">
        <div
          className={`w-6 h-6 rounded-full flex items-center justify-center text-xs font-bold ${
            isComplete ? 'bg-fill-green text-fill-ink' : colorClasses[color]
          }`}
        >
          {isComplete ? <Check width={14} height={14} /> : step}
        </div>
        <span
          className={`text-sm font-medium ${isComplete ? 'text-sc-fg-muted line-through' : 'text-sc-fg-primary'}`}
        >
          {title}
        </span>
      </div>
      <p className="text-xs text-sc-fg-muted mb-3">{description}</p>
      {action}
    </div>
  );
}
