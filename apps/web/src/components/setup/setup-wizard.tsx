'use client';

import { useCallback, useEffect, useState } from 'react';
import { EntryFrame } from '@/components/entry/entry-frame';
import { StepHexes } from '@/components/entry/entry-parts';
import type { SetupStatus } from '@/lib/api/admin';
import { AdminAccountStep } from './steps/admin-account-step';
import { ApiKeysStep } from './steps/api-keys-step';
import { ConnectStep } from './steps/connect-step';
import { WelcomeStep } from './steps/welcome-step';

type SetupStep = 'welcome' | 'api-keys' | 'admin' | 'connect';

interface SetupWizardProps {
  initialStatus: SetupStatus | undefined;
  onComplete: () => void;
}

const STEP_STORAGE_KEY = 'sibyl-setup-step';

/** The keys step exists only while the server has no ready model provider. */
export function setupSteps(status: SetupStatus | undefined): SetupStep[] {
  return status?.providers_configured
    ? ['welcome', 'admin', 'connect']
    : ['welcome', 'api-keys', 'admin', 'connect'];
}

function getStoredStep(steps: SetupStep[]): SetupStep {
  if (typeof window === 'undefined') return 'welcome';
  try {
    const stored = sessionStorage.getItem(STEP_STORAGE_KEY);
    if (stored && steps.includes(stored as SetupStep)) {
      return stored as SetupStep;
    }
  } catch {
    // sessionStorage may throw in restricted browsers (e.g., Safari private mode)
  }
  return 'welcome';
}

export function SetupWizard({ initialStatus, onComplete }: SetupWizardProps) {
  // Fixed at mount: saving keys refreshes the status, and a list rebuilt from it
  // would drop the step the owner is standing on.
  const [steps] = useState(() => setupSteps(initialStatus));
  const [step, setStep] = useState<SetupStep>(() => getStoredStep(steps));

  // Persist step to sessionStorage so tab switches don't reset progress
  useEffect(() => {
    try {
      sessionStorage.setItem(STEP_STORAGE_KEY, step);
    } catch {
      // sessionStorage may throw in restricted browsers
    }
  }, [step]);

  // Clear stored step on completion
  const handleComplete = useCallback(() => {
    try {
      sessionStorage.removeItem(STEP_STORAGE_KEY);
    } catch {
      // sessionStorage may throw in restricted browsers
    }
    onComplete();
  }, [onComplete]);

  const currentIndex = steps.indexOf(step);

  const handleNext = useCallback(() => {
    const nextIndex = currentIndex + 1;
    if (nextIndex < steps.length) {
      setStep(steps[nextIndex]);
    }
  }, [currentIndex, steps]);

  const handleBack = useCallback(() => {
    const prevIndex = currentIndex - 1;
    if (prevIndex >= 0) {
      setStep(steps[prevIndex]);
    }
  }, [currentIndex, steps]);

  const handleApiKeysValidated = useCallback(
    (valid: boolean) => {
      if (valid) {
        handleNext();
      }
    },
    [handleNext]
  );

  const handleAccountCreated = useCallback(() => {
    handleNext();
  }, [handleNext]);

  // The welcome screen introduces the steps and is not one of them.
  const total = steps.length - 1;

  return (
    <EntryFrame lit={currentIndex / total}>
      <div key={step} className="animate-fade-in">
        {currentIndex > 0 && <StepHexes step={currentIndex} total={total} />}
        {step === 'welcome' && (
          <WelcomeStep
            onNext={handleNext}
            needsKeys={steps.includes('api-keys')}
            configuredProviders={
              initialStatus?.providers_configured ? initialStatus.configured_providers : []
            }
          />
        )}
        {step === 'api-keys' && (
          <ApiKeysStep
            initialStatus={initialStatus}
            onBack={handleBack}
            onValidated={handleApiKeysValidated}
          />
        )}
        {step === 'admin' && (
          <AdminAccountStep onBack={handleBack} onAccountCreated={handleAccountCreated} />
        )}
        {step === 'connect' && <ConnectStep onFinish={handleComplete} />}
      </div>
    </EntryFrame>
  );
}
