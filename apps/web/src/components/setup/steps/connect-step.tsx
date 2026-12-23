'use client';

import { ConnectPanel } from '@/components/connect';
import { ENTRY_BUTTON, EntryHeading } from '@/components/entry/entry-parts';

interface ConnectStepProps {
  onFinish: () => void;
}

export function ConnectStep({ onFinish }: ConnectStepProps) {
  return (
    <>
      <EntryHeading focus lead="Your account is ready. Now give your agents the same memory.">
        connect your tools.
      </EntryHeading>
      <ConnectPanel />
      <button type="button" onClick={onFinish} className={`${ENTRY_BUTTON} mt-9`}>
        open Sibyl
      </button>
    </>
  );
}
