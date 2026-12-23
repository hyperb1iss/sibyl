import type { ReactNode } from 'react';
import { NavArrowDown } from '@/components/ui/icons';

/** The side padding of an article's text, for blocks that line up with it. */
export const ARTICLE_INSET = 'px-[clamp(1.375rem,3vw,2.75rem)]';

/** A closed row that opens onto the plumbing: IDs, codes, raw records. */
export function Disclosure({
  label,
  children,
  inset = 'px-5.5',
}: {
  label: string;
  children: ReactNode;
  /** Side padding, to match whatever sits above it. */
  inset?: string;
}) {
  return (
    <details className="group/disclosure bg-sc-bg-elevated">
      <summary
        className={`flex min-h-14 cursor-pointer list-none items-center justify-between gap-4 text-lg font-semibold transition-colors duration-100 -outline-offset-3 hover:bg-sc-bg-surface [&::-webkit-details-marker]:hidden ${inset}`}
      >
        {label}
        <NavArrowDown
          aria-hidden="true"
          className="size-5 shrink-0 text-sc-fg-muted transition-transform duration-100 group-open/disclosure:rotate-180"
        />
      </summary>
      <div className={`pt-2 pb-6 ${inset}`}>{children}</div>
    </details>
  );
}

/** A short list of facts, each named on the left. Rows without a value are left out. */
export function Facts({
  rows,
  className = '',
}: {
  rows: { label: string; value: ReactNode; mono?: boolean }[];
  className?: string;
}) {
  const known = rows.filter(
    ({ value }) => value !== null && value !== undefined && value !== '' && value !== false
  );
  if (known.length === 0) return null;
  return (
    <dl className={`flex flex-col gap-3 ${className}`}>
      {known.map(({ label, value, mono }) => (
        <div key={label} className="flex flex-col gap-x-6 sm:flex-row">
          <dt className="shrink-0 font-semibold sm:w-44">{label}</dt>
          <dd
            className={`min-w-0 text-sc-fg-muted [overflow-wrap:anywhere] ${mono ? 'font-mono text-sm sm:pt-0.5' : ''}`}
          >
            {value}
          </dd>
        </div>
      ))}
    </dl>
  );
}
