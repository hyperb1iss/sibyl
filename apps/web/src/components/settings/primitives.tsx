'use client';

import { type ReactNode, useId, useState } from 'react';
import { NavArrowDown } from '@/components/ui/icons';

interface SettingsPageHeaderProps {
  title: ReactNode;
  /** Only for something the page itself cannot show. */
  lead?: ReactNode;
  actions?: ReactNode;
}

export function SettingsPageHeader({ title, lead, actions }: SettingsPageHeaderProps) {
  return (
    <header className="mb-10 flex flex-wrap items-end justify-between gap-x-8 gap-y-5">
      <div className="min-w-0">
        <h1 className="text-display wrap-anywhere">{title}</h1>
        {lead && <p className="mt-4 max-w-2xl text-xl text-sc-fg-muted">{lead}</p>}
      </div>
      {actions && <div className="flex flex-wrap gap-1">{actions}</div>}
    </header>
  );
}

interface SettingsSectionProps {
  title: string;
  lead?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
}

/** A heading and the rows under it, 4px apart. */
export function SettingsSection({ title, lead, actions, children }: SettingsSectionProps) {
  const headingId = useId();
  return (
    <section aria-labelledby={headingId} className="mt-14 first:mt-0">
      <div className="mb-5 flex flex-wrap items-end justify-between gap-x-8 gap-y-3">
        <div className="min-w-0">
          <h2 id={headingId} className="text-title">
            {title}
          </h2>
          {lead && <p className="mt-2 max-w-2xl text-lg text-sc-fg-muted">{lead}</p>}
        </div>
        {actions && <div className="flex flex-wrap gap-1">{actions}</div>}
      </div>
      <div className="flex flex-col gap-1">{children}</div>
    </section>
  );
}

interface SettingsRowProps {
  label: ReactNode;
  hint?: ReactNode;
  /** The control this row's label names, when it is a single field. */
  htmlFor?: string;
  children?: ReactNode;
}

/** One setting: what it is on the left, the control on the right. */
export function SettingsRow({ label, hint, htmlFor, children }: SettingsRowProps) {
  const Label = htmlFor ? 'label' : 'span';
  return (
    <div className="flex min-h-19 flex-wrap items-center justify-between gap-x-4 gap-y-3 bg-sc-bg-elevated px-5.5 py-4 sm:gap-x-8">
      <div className="min-w-0 flex-[1_1_11rem]">
        <Label
          {...(htmlFor && { htmlFor })}
          className="block text-xl leading-snug font-semibold font-wide wrap-anywhere"
        >
          {label}
        </Label>
        {hint && <div className="mt-0.5 text-sc-fg-muted wrap-anywhere">{hint}</div>}
      </div>
      {children && <div className="flex max-w-full flex-wrap items-center gap-1">{children}</div>}
    </div>
  );
}

/** A block of fields that belong to one action, in place of a row. */
export function SettingsForm({
  onSubmit,
  children,
}: {
  onSubmit: (event: React.FormEvent<HTMLFormElement>) => void;
  children: ReactNode;
}) {
  return (
    <form onSubmit={onSubmit} className="flex flex-col gap-5 bg-sc-bg-elevated px-5.5 py-6">
      {children}
    </form>
  );
}

interface SettingsFieldProps {
  label: string;
  hint?: ReactNode;
  htmlFor?: string;
  children: ReactNode;
}

export function SettingsField({ label, hint, htmlFor, children }: SettingsFieldProps) {
  const Label = htmlFor ? 'label' : 'span';
  return (
    <div className="min-w-0">
      <Label {...(htmlFor && { htmlFor })} className="mb-1.5 block font-semibold">
        {label}
      </Label>
      {children}
      {hint && <div className="mt-1.5 text-sm text-sc-fg-muted">{hint}</div>}
    </div>
  );
}

/** Names the variable that owns a setting the server's environment controls. */
export function ServerOwnedNote({ envVar }: { envVar: string }) {
  return (
    <>
      Set by <code className="break-all text-[0.9em] text-sc-fg-primary">{envVar}</code> on the
      server.
    </>
  );
}

interface DisclosureProps {
  label: string;
  children: ReactNode;
  defaultOpen?: boolean;
}

/** Rarely needed things, one press away. The content stays mounted, so closing it loses nothing. */
export function Disclosure({ label, children, defaultOpen = false }: DisclosureProps) {
  const [open, setOpen] = useState(defaultOpen);
  const contentId = useId();
  return (
    <div className="flex flex-col gap-1">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={contentId}
        onClick={() => setOpen(value => !value)}
        className="flex min-h-14 items-center justify-between gap-4 bg-sc-bg-elevated px-5.5 text-left text-lg font-semibold -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
      >
        {label}
        <NavArrowDown
          width={20}
          height={20}
          className={`shrink-0 text-sc-fg-muted transition-transform duration-100 ${open ? 'rotate-180' : ''}`}
        />
      </button>
      <div id={contentId} hidden={!open} className="flex flex-col gap-1">
        {children}
      </div>
    </div>
  );
}

/** What went wrong and the way out of it, on solid color. */
export function SettingsProblem({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div
      role="alert"
      className="flex flex-wrap items-center justify-between gap-x-8 gap-y-3 bg-fill-red px-5.5 py-5 text-lg font-semibold text-fill-ink wrap-anywhere"
    >
      <div className="min-w-0">{children}</div>
      {action}
    </div>
  );
}

/** A quiet sentence where a list has nothing to show. */
export function SettingsEmpty({ children }: { children: ReactNode }) {
  return <p className="bg-sc-bg-elevated px-5.5 py-6 text-lg text-sc-fg-muted">{children}</p>;
}

export function SettingsRowsSkeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div className="flex animate-pulse flex-col gap-1" aria-hidden="true">
      {Array.from({ length: rows }, (_, index) => (
        <div key={index} className="h-19 bg-sc-bg-elevated" />
      ))}
    </div>
  );
}

/** Pass the title when the page already knows it, so it does not move once data lands. */
export function SettingsPageSkeleton({ title, rows = 4 }: { title?: string; rows?: number }) {
  return (
    <output className="block" aria-busy="true" aria-label="Loading">
      {title ? (
        <SettingsPageHeader title={title} />
      ) : (
        <div className="mb-10 h-[clamp(2.6rem,5.3vw,4.75rem)] w-3/5 animate-pulse bg-sc-bg-elevated" />
      )}
      <SettingsRowsSkeleton rows={rows} />
    </output>
  );
}
