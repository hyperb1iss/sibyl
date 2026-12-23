'use client';

import { ConnectPanel } from '@/components/connect';
import { ENTRY_BUTTON, EntryHeading } from '@/components/entry/entry-parts';
import { StepExits } from './step-exits';

interface ConnectStepProps {
  onBack: () => void;
  onNext: () => void;
  onSkip: () => void;
}

export function ConnectStep({ onBack, onNext, onSkip }: ConnectStepProps) {
  return (
    <>
      <EntryHeading focus>connect your tools.</EntryHeading>
      <ConnectPanel />
      <button type="button" onClick={onNext} className={`${ENTRY_BUTTON} mt-9`}>
        continue
      </button>
      <StepExits onBack={onBack} onSkip={onSkip} />
    </>
  );
}
