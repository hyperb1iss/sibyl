'use client';

import Link from 'next/link';
import { ExternalLink } from '@/components/ui/icons';
import type { CodeExampleResult } from '@/lib/api/search';
import { formatScorePercent } from '@/lib/constants/formatting';

// Language identity mapped onto the SilkCircuit palette so the chips stay
// distinguishable yet theme-correct in both neon and dawn (no frozen brand hex).
const LANGUAGE_COLORS: Record<string, string> = {
  python: 'bg-fill-cyan text-fill-ink',
  typescript: 'bg-fill-cyan text-fill-ink',
  javascript: 'bg-fill-yellow text-fill-ink',
  rust: 'bg-fill-orange text-fill-ink',
  go: 'bg-fill-cyan text-fill-ink',
  java: 'bg-fill-orange text-fill-ink',
  ruby: 'bg-fill-red text-fill-ink',
  php: 'bg-fill-magenta text-fill-ink',
  css: 'bg-fill-magenta text-fill-ink',
  html: 'bg-fill-coral text-fill-ink',
  bash: 'bg-sc-fg-subtle/20 text-sc-fg-muted',
  shell: 'bg-sc-fg-subtle/20 text-sc-fg-muted',
  sql: 'bg-fill-yellow text-fill-ink',
  json: 'bg-fill-yellow text-fill-ink',
  yaml: 'bg-fill-coral text-fill-ink',
  markdown: 'bg-fill-cyan text-fill-ink',
};

interface CodeResultProps {
  result: CodeExampleResult;
}

/**
 * Display a code example search result.
 * Shows syntax highlighted code with context.
 */
export function CodeResult({ result }: CodeResultProps) {
  const scorePercent = formatScorePercent(result.similarity);
  const language = result.language?.toLowerCase() || 'code';
  const langColor = LANGUAGE_COLORS[language] || 'bg-fill-magenta text-fill-ink';

  // Truncate code for display (first ~15 lines)
  const codeLines = result.code.split('\n');
  const displayCode = codeLines.slice(0, 15).join('\n');
  const hasMore = codeLines.length > 15;

  const internalUrl = `/sources/${result.source_id}/documents/${result.document_id}`;

  return (
    <Link
      href={internalUrl}
      className="block bg-sc-bg-elevated rounded-xl overflow-hidden transition-all duration-200 hover:bg-sc-bg-surface"
    >
      {/* Header */}
      <div className="flex items-center justify-between gap-3 px-4 py-3 border-b-4 border-sc-bg-dark">
        <div className="flex items-center gap-2 min-w-0">
          <span className={`shrink-0 px-2 py-0.5 text-xs font-medium rounded ${langColor}`}>
            {result.language || 'code'}
          </span>
          <span className="text-xs text-sc-fg-subtle truncate">{result.source_name}</span>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <div className="w-16 h-1.5 bg-sc-bg-highlight rounded-full overflow-hidden">
            <div
              className="h-full bg-sc-violet rounded-full transition-all duration-200"
              style={{ width: `${scorePercent}%` }}
            />
          </div>
          <span className="text-xs text-sc-fg-muted">{scorePercent}%</span>
        </div>
      </div>

      {/* Heading Path */}
      {result.heading_path.length > 0 && (
        <div className="flex items-center gap-1 px-4 py-2 text-xs text-sc-fg-muted bg-sc-bg-highlight overflow-x-auto">
          {result.heading_path.map((heading, i) => (
            <span
              key={`path-${i}-${heading.slice(0, 20)}`}
              className="flex items-center gap-1 shrink-0"
            >
              {i > 0 && <span className="text-sc-fg-subtle">/</span>}
              <span className="truncate max-w-[150px]">{heading}</span>
            </span>
          ))}
        </div>
      )}

      {/* Code Block */}
      <div className="relative">
        <pre className="p-4 text-sm overflow-x-auto bg-sc-bg-dark">
          <code className="font-mono text-sc-fg-primary leading-relaxed whitespace-pre">
            {displayCode}
          </code>
        </pre>
        {hasMore && (
          <div className="absolute bottom-0 left-0 right-0 h-12 bg-sc-bg-elevated flex items-end justify-center pb-2">
            <span className="text-xs text-sc-fg-subtle px-2 py-1 bg-sc-bg-highlight rounded">
              +{codeLines.length - 15} more lines
            </span>
          </div>
        )}
      </div>

      {/* Context (if available) */}
      {result.context && (
        <div className="px-4 py-2 border-t-4 border-sc-bg-dark bg-sc-bg-highlight">
          <p className="text-xs text-sc-fg-muted line-clamp-2">{result.context}</p>
        </div>
      )}

      {/* Footer */}
      <div className="flex items-center justify-between px-4 py-2 border-t-4 border-sc-bg-dark">
        <span className="text-sm font-medium text-sc-fg-primary truncate">{result.title}</span>
        <div className="flex items-center gap-2 shrink-0">
          <span className="text-xs text-sc-fg-subtle">{new URL(result.url).hostname}</span>
          <button
            type="button"
            onClick={e => {
              e.preventDefault();
              e.stopPropagation();
              window.open(result.url, '_blank', 'noopener,noreferrer');
            }}
            className="p-1 text-sc-fg-subtle hover:text-sc-fg-primary transition-colors"
            title="Open original page"
          >
            <ExternalLink width={14} height={14} />
          </button>
        </div>
      </div>
    </Link>
  );
}

interface CodeResultListProps {
  results: CodeExampleResult[];
}

/**
 * Display a list of code example results.
 */
export function CodeResultList({ results }: CodeResultListProps) {
  if (results.length === 0) {
    return null;
  }

  return (
    <div className="space-y-3">
      {results.map(result => (
        <CodeResult key={result.chunk_id} result={result} />
      ))}
    </div>
  );
}
