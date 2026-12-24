import { Code } from '@/components/ui/icons';
import type { CodeExampleResult } from '@/lib/api/search';
import { ResultRow } from './result-row';

const LINES_SHOWN = 15;

/** A code example from a page Sibyl has read. */
export function CodeResult({ result }: { result: CodeExampleResult }) {
  const lines = result.code.split('\n');
  const more = lines.length - LINES_SHOWN;

  return (
    <ResultRow
      label={result.language || 'code'}
      icon={Code}
      fill="bg-fill-green text-fill-ink"
      title={result.title}
      href={`/sources/${result.source_id}/documents/${result.document_id}`}
      url={result.url}
      aside={<p className="font-semibold text-sc-fg-primary">{result.source_name}</p>}
    >
      {result.context && <p className="mt-0.5 line-clamp-2 text-sc-fg-muted">{result.context}</p>}
      <pre className="relative z-10 mt-3 overflow-x-auto bg-sc-bg-dark px-4 py-3 font-mono text-base leading-relaxed">
        <code>{lines.slice(0, LINES_SHOWN).join('\n')}</code>
      </pre>
      {more > 0 && (
        <p className="mt-2 text-sc-fg-muted">
          {more === 1 ? 'one more line' : `${more} more lines`} on the page
        </p>
      )}
    </ResultRow>
  );
}
