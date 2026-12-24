'use client';

import { type ComponentProps, type ReactNode, useEffect, useRef } from 'react';
import { Input } from '@/components/ui/input';

/** One big full-width button. The page's one action wears it; so does a link that is that action. */
export const ENTRY_BUTTON =
  'flex min-h-15 w-full items-center justify-center bg-fill-magenta px-6 text-xl font-bold font-wide text-fill-ink transition-colors duration-100 hover:bg-fill-magenta-bright disabled:cursor-not-allowed disabled:opacity-50';

/** The same size without the color, for the other ways in. */
export const ENTRY_BUTTON_QUIET =
  'flex min-h-15 w-full items-center justify-center bg-sc-bg-highlight px-6 text-xl font-bold font-wide text-sc-fg-primary transition-colors duration-100 hover:bg-sc-bg-surface';

export const ENTRY_LINK =
  'inline-flex min-h-11 items-center text-lg text-sc-fg-muted underline underline-offset-4 transition-colors duration-100 hover:text-sc-fg-primary';

/** The one thing a screen says, and the sentence that goes with it. */
export function EntryHeading({
  children,
  lead,
  focus = false,
}: {
  children: ReactNode;
  lead?: ReactNode;
  /** Move focus here on arrival, for a step that replaced the button that led to it. */
  focus?: boolean;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (focus) heading.current?.focus();
  }, [focus]);

  return (
    <div className="mb-9">
      <h1
        ref={heading}
        tabIndex={focus ? -1 : undefined}
        className="text-[clamp(2.75rem,4.4vw,4.25rem)] leading-[0.95] outline-none"
      >
        {children}
      </h1>
      {lead && <p className="mt-5 text-xl text-sc-fg-muted">{lead}</p>}
    </div>
  );
}

export function EntryField({
  id,
  label,
  hint,
  className = '',
  ...input
}: ComponentProps<typeof Input> & { id: string; label: string; hint?: string }) {
  const hintId = hint ? `${id}-hint` : undefined;
  return (
    <div>
      <label htmlFor={id} className="mb-2 block text-lg font-semibold font-wide">
        {label}
      </label>
      <Input
        id={id}
        aria-describedby={hintId}
        className={`h-15 px-5 text-xl ${className}`}
        {...input}
      />
      {hint && (
        <p id={hintId} className="mt-2 text-sc-fg-muted">
          {hint}
        </p>
      )}
    </div>
  );
}

/** What just happened, as a solid block: red when it failed, green when it worked. */
export function EntryNotice({ tone, children }: { tone: 'bad' | 'good'; children: ReactNode }) {
  return (
    <p
      role={tone === 'bad' ? 'alert' : 'status'}
      className={`px-5 py-4 text-lg font-semibold text-fill-ink ${
        tone === 'bad' ? 'bg-fill-red' : 'bg-fill-green'
      }`}
    >
      {children}
    </p>
  );
}

/** In place of a page that cannot say anything true until the server answers. */
export function ServerNotAnswering() {
  return (
    <>
      <EntryHeading focus lead="Check that Sibyl's server is running, then try again.">
        the server isn't answering.
      </EntryHeading>
      <button
        type="button"
        onClick={() => window.location.reload()}
        className={`${ENTRY_BUTTON} max-w-md`}
      >
        try again
      </button>
    </>
  );
}

/** The shape of a form that is on its way. */
export function EntrySkeleton({ label = 'Loading' }: { label?: string }) {
  return (
    <div role="status" aria-label={label} className="flex max-w-md animate-pulse flex-col gap-6">
      <div className="mb-4 h-16 w-2/3 bg-sc-bg-elevated" />
      <div className="h-23 bg-sc-bg-elevated" />
      <div className="h-23 bg-sc-bg-elevated" />
      <div className="h-15 bg-sc-bg-elevated" />
    </div>
  );
}

/** How far along a wizard is: one hexagon per step. */
export function StepHexes({ step, total }: { step: number; total: number }) {
  return (
    <div className="mb-6 flex items-center gap-4">
      <span aria-hidden="true" className="flex gap-1">
        {Array.from({ length: total }, (_, index) => (
          <span
            key={index}
            className={`hex w-8 ${
              index + 1 < step
                ? 'bg-fill-cyan'
                : index + 1 === step
                  ? 'bg-fill-magenta'
                  : 'bg-sc-bg-surface'
            }`}
          />
        ))}
      </span>
      <p className="text-lg font-semibold">
        step {step} of {total}
      </p>
    </div>
  );
}
