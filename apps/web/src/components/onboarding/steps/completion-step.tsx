'use client';

import { ENTRY_BUTTON, EntryHeading } from '@/components/entry/entry-parts';

interface CompletionStepProps {
  onFinish: () => void;
}

export function CompletionStep({ onFinish }: CompletionStepProps) {
  return (
    <>
      <EntryHeading
        focus
        lead="Ask your memory anything, from any page. It gets better with everything you and your agents save."
      >
        you're in.
      </EntryHeading>
      <button type="button" onClick={onFinish} className={ENTRY_BUTTON}>
        open Sibyl
      </button>
    </>
  );
}
