'use client';

import * as DialogPrimitive from '@radix-ui/react-dialog';
import { useCallback, useState } from 'react';
import { EntryFrame } from '@/components/entry/entry-frame';
import { ENTRY_LINK, StepHexes } from '@/components/entry/entry-parts';
import { ApiKeysStep } from '@/components/setup/steps/api-keys-step';
import type { SetupStatus } from '@/lib/api/admin';
import { useSetupStatus } from '@/lib/hooks/admin';
import { useMe, useUpdatePreferences } from '@/lib/hooks/auth';
import { CompletionStep } from './steps/completion-step';
import { ConnectStep } from './steps/connect-step';
import { ProjectStep } from './steps/project-step';
import { TaskStep } from './steps/task-step';
import { WelcomeStep } from './steps/welcome-step';

type OnboardingStep = 'welcome' | 'models' | 'connect' | 'project' | 'task' | 'complete';

/**
 * Everyone connects their tools. Only an instance admin on a server whose
 * model providers are not ready also sees the keys step: members could not
 * change server settings anyway, and a ready provider (Bedrock included) needs none.
 */
export function onboardingSteps(
  status: SetupStatus | undefined,
  isAdmin: boolean
): OnboardingStep[] {
  const needsModels = isAdmin && status !== undefined && !status.providers_configured;
  return ['welcome', ...(needsModels ? (['models'] as const) : []), 'connect', 'project', 'task'];
}

interface OnboardingWizardProps {
  onComplete: () => void;
}

export function OnboardingWizard({ onComplete }: OnboardingWizardProps) {
  const [step, setStep] = useState<OnboardingStep>('welcome');
  const [createdProjectId, setCreatedProjectId] = useState<string | null>(null);
  const updatePreferences = useUpdatePreferences();
  const { data: me } = useMe();
  const { data: setupStatus } = useSetupStatus();
  // The list is fixed at the first step forward taken with the user and status
  // loaded: saving keys refreshes the status, and a rebuilt list would drop the
  // step they are standing on. Until both load, the list may still grow.
  const [frozenSteps, setFrozenSteps] = useState<OnboardingStep[] | null>(null);
  const steps = frozenSteps ?? onboardingSteps(setupStatus, me?.user.is_admin === true);
  const stepIndex = steps.indexOf(step);
  const loaded = me !== undefined && setupStatus !== undefined;

  const goNext = useCallback(() => {
    if (loaded) setFrozenSteps(steps);
    setStep(steps[stepIndex + 1] ?? 'complete');
  }, [loaded, steps, stepIndex]);

  const goBack = useCallback(() => {
    setStep(steps[Math.max(0, stepIndex - 1)]);
  }, [steps, stepIndex]);

  const handleComplete = useCallback(async () => {
    await updatePreferences.mutateAsync({ is_onboarded: true });
    onComplete();
  }, [updatePreferences, onComplete]);

  const handleSkip = useCallback(async () => {
    await handleComplete();
  }, [handleComplete]);

  const handleProjectCreated = useCallback((projectId: string) => {
    setCreatedProjectId(projectId);
    setStep('task');
  }, []);

  // The welcome screen introduces the steps and is not one of them.
  const total = steps.length - 1;

  return (
    <DialogPrimitive.Root open>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Content
          aria-describedby={undefined}
          // Leaving marks onboarding as done for good, so it takes a button.
          onEscapeKeyDown={event => event.preventDefault()}
          className="fixed inset-0 z-50 overflow-y-auto overscroll-contain bg-sc-bg-dark outline-none"
        >
          <DialogPrimitive.Title asChild>
            <p className="sr-only">Welcome to Sibyl</p>
          </DialogPrimitive.Title>
          <EntryFrame as="div" lit={step === 'complete' ? 1 : stepIndex / (total + 1)}>
            <div key={step} className="animate-fade-in">
              {stepIndex > 0 && <StepHexes step={stepIndex} total={total} />}
              {step === 'welcome' && (
                <WelcomeStep name={me?.user.name} onNext={goNext} onSkip={handleSkip} />
              )}
              {step === 'models' && (
                <>
                  <ApiKeysStep
                    initialStatus={setupStatus}
                    onBack={goBack}
                    onValidated={valid => valid && goNext()}
                  />
                  <button type="button" onClick={goNext} className={ENTRY_LINK}>
                    set up models later
                  </button>
                </>
              )}
              {step === 'connect' && (
                <ConnectStep onBack={goBack} onNext={goNext} onSkip={handleSkip} />
              )}
              {step === 'project' && (
                <ProjectStep onBack={goBack} onNext={handleProjectCreated} onSkip={handleSkip} />
              )}
              {step === 'task' && (
                <TaskStep
                  projectId={createdProjectId}
                  onBack={goBack}
                  onNext={() => setStep('complete')}
                  onSkip={handleSkip}
                />
              )}
              {step === 'complete' && <CompletionStep onFinish={handleComplete} />}
            </div>
          </EntryFrame>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
