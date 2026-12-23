import { ENTRY_LINK } from '@/components/entry/entry-parts';

/** The quiet ways out of an onboarding step, under its one action. */
export function StepExits({ onBack, onSkip }: { onBack: () => void; onSkip: () => void }) {
  return (
    <div className="mt-4 flex flex-wrap gap-x-8">
      <button type="button" onClick={onBack} className={ENTRY_LINK}>
        back
      </button>
      <button type="button" onClick={onSkip} className={ENTRY_LINK}>
        skip the rest
      </button>
    </div>
  );
}
