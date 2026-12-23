'use client';

import { ENTRY_BUTTON, ENTRY_LINK, EntryHeading } from '@/components/entry/entry-parts';

interface WelcomeStepProps {
  /** Who just arrived, once we know. */
  name?: string;
  onNext: () => void;
  onSkip: () => void;
}

export function WelcomeStep({ name, onNext, onSkip }: WelcomeStepProps) {
  const first = name?.trim().split(/\s+/)[0];
  return (
    <>
      <EntryHeading
        focus
        lead="Sibyl is one memory for you, your team and every agent you work with. What one of you learns, the rest know."
      >
        {first ? `hi, ${first}.` : 'hi there.'}
      </EntryHeading>
      <button type="button" onClick={onNext} className={ENTRY_BUTTON}>
        get started
      </button>
      <button type="button" onClick={onSkip} className={`${ENTRY_LINK} mt-4`}>
        skip for now
      </button>
    </>
  );
}
