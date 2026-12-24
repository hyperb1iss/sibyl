import Link from 'next/link';
import type { ReactNode } from 'react';
import { ExternalLink, type IconComponent } from '@/components/ui/icons';
import { HexIcon } from '@/components/ui/kind-hex';

/** Text with the words that matched marked in it, as the server sends them. */
export function Highlighted({ value }: { value: string }) {
  return value.split(/<mark>([\s\S]*?)<\/mark>/g).map((part, index) =>
    index % 2 === 1 ? (
      <mark key={`${index}-${part.slice(0, 12)}`} className="bg-fill-cyan px-1 text-fill-ink">
        {part}
      </mark>
    ) : (
      part.replace(/<\/?mark>/g, '')
    )
  );
}

interface ResultRowProps {
  /** What sort of thing it is, as an icon on its own color. */
  label: string;
  icon: IconComponent;
  fill: string;
  title: string;
  href: string;
  /** Where it came from, or who saved it. */
  aside?: ReactNode;
  /** The page it was read from, on its own site. */
  url?: string | null;
  children?: ReactNode;
}

/** One thing a search found. The whole row opens it. */
export function ResultRow({
  label,
  icon,
  fill,
  title,
  href,
  aside,
  url,
  children,
}: ResultRowProps) {
  return (
    <article className="relative flex gap-4.5 bg-sc-bg-elevated px-4.5 py-3 transition-colors duration-100 hover:bg-sc-bg-surface">
      <HexIcon icon={icon} fill={fill} label={label} />
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-8 gap-y-1">
        <div className="min-w-0 flex-[3_1_20rem]">
          <h2
            title={title}
            className="text-lg leading-snug font-semibold font-wide [overflow-wrap:anywhere]"
          >
            <Link
              href={href}
              className="line-clamp-2 outline-offset-0 after:absolute after:inset-0"
            >
              {title}
            </Link>
          </h2>
          {children}
        </div>
        {(aside || url) && (
          <div className="min-w-0 text-sc-fg-muted">
            {aside}
            {url && (
              <a
                href={url}
                target="_blank"
                rel="noopener noreferrer"
                className="relative z-10 flex min-h-11 w-fit max-w-full items-center gap-1.5 text-sc-cyan hover:underline"
              >
                <span className="truncate">{siteOf(url)}</span>
                <ExternalLink width={16} height={16} aria-label="opens in a new tab" />
              </a>
            )}
          </div>
        )}
      </div>
    </article>
  );
}

/** The site an address is on, or the address when it isn't one. */
function siteOf(url: string): string {
  return URL.canParse(url) ? new URL(url).hostname || url : url;
}

export function ResultRowSkeleton() {
  return (
    <div className="flex h-22 animate-pulse gap-4.5 bg-sc-bg-elevated px-4.5 py-3.5">
      <div className="hex w-10 shrink-0 self-start bg-sc-bg-surface" />
      <div className="flex-1 space-y-3 pt-2">
        <div className="h-5 w-3/5 bg-sc-bg-highlight" />
        <div className="h-4 w-4/5 bg-sc-bg-highlight" />
      </div>
    </div>
  );
}
