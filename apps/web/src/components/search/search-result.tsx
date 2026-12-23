import Link from 'next/link';
import { ExternalLink } from '@/components/ui/icons';
import { getEntityFill } from '@/lib/constants/entities';
import { getSearchResultHref } from '@/lib/search-links';

interface SearchResult {
  id: string;
  type: string;
  name: string;
  content?: string | null;
  score: number;
  url?: string | null;
  result_origin?: 'graph' | 'document' | 'raw_memory';
  metadata?: Record<string, unknown>;
}

interface SearchResultCardProps {
  result: SearchResult;
}

function HighlightedText({ value }: { value: string }) {
  const parts = value.split(/(<mark>|<\/mark>)/g);
  let active = false;

  return (
    <>
      {parts.map((part, index) => {
        if (part === '<mark>') {
          active = true;
          return null;
        }
        if (part === '</mark>') {
          active = false;
          return null;
        }
        if (!part) {
          return null;
        }
        if (active) {
          return (
            <mark
              key={`${index}-${part.slice(0, 12)}`}
              className="rounded bg-fill-cyan px-0.5 text-fill-ink"
            >
              {part}
            </mark>
          );
        }
        return <span key={`${index}-${part.slice(0, 12)}`}>{part}</span>;
      })}
    </>
  );
}

export function SearchResultCard({ result }: SearchResultCardProps) {
  const externalUrl = result.url;

  return (
    <article className="relative flex flex-col bg-sc-bg-elevated transition-colors duration-100 hover:bg-sc-bg-surface sm:flex-row">
      <span
        className={`shrink-0 px-4.5 py-1.5 font-bold font-wide sm:w-32 sm:py-4 ${getEntityFill(result.type)}`}
      >
        {result.type.replace(/_/g, ' ')}
      </span>
      <div className="min-w-0 flex-1 px-4.5 py-4">
        <h3 className="text-xl font-semibold">
          {/* The whole row is the link; the source link below sits above it. */}
          <Link href={getSearchResultHref(result)} className="after:absolute after:inset-0">
            {result.name}
          </Link>
        </h3>
        {result.content && (
          <p className="mt-1 line-clamp-2 text-sc-fg-muted">
            <HighlightedText value={result.content} />
          </p>
        )}
        {externalUrl && (
          <a
            href={externalUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="relative z-10 mt-2 inline-flex max-w-full items-center gap-1.5 text-sm text-sc-cyan hover:underline"
          >
            <span className="truncate">{externalUrl}</span>
            <ExternalLink width={14} height={14} aria-label="opens in a new tab" />
          </a>
        )}
      </div>
    </article>
  );
}

export function SearchResultSkeleton() {
  return (
    <div className="flex animate-pulse bg-sc-bg-elevated">
      <div className="w-32 shrink-0 bg-sc-bg-surface" />
      <div className="flex-1 space-y-2.5 p-4.5">
        <div className="h-6 w-3/5 bg-sc-bg-highlight" />
        <div className="h-4 w-full bg-sc-bg-highlight" />
      </div>
    </div>
  );
}
