import { Book } from '@/components/ui/icons';
import type { RAGChunkResult, RAGPageResult } from '@/lib/api/search';
import { Highlighted, ResultRow } from './result-row';

const FILL = 'bg-fill-green text-fill-ink';
const HEADINGS_SHOWN = 4;

/** A passage from a page Sibyl has read. */
function DocPassage({ result }: { result: RAGChunkResult }) {
  // The first heading is often the page's own title.
  const path = result.heading_path.filter(heading => heading !== result.title);
  return (
    <ResultRow
      label="docs"
      icon={Book}
      fill={FILL}
      title={result.title}
      href={`/sources/${result.source_id}/documents/${result.document_id}`}
      url={result.url}
      aside={<p className="font-semibold text-sc-fg-primary">{result.source_name}</p>}
    >
      {path.length > 0 && <p className="mt-0.5 font-semibold">{path.join(' / ')}</p>}
      <p className="mt-0.5 line-clamp-1 text-sc-fg-muted">
        <Highlighted value={result.snippet || result.content} />
      </p>
    </ResultRow>
  );
}

function DocPage({ result }: { result: RAGPageResult }) {
  const more = result.headings.length - HEADINGS_SHOWN;
  return (
    <ResultRow
      label="docs"
      icon={Book}
      fill={FILL}
      title={result.title}
      href={`/sources/${result.source_id}/documents/${result.document_id}`}
      url={result.url}
      aside={
        <>
          <p className="font-semibold text-sc-fg-primary">{result.source_name}</p>
          <p>{result.word_count.toLocaleString('en-US')} words</p>
        </>
      }
    >
      {result.headings.length > 0 && (
        <p className="mt-0.5 font-semibold">
          {result.headings.slice(0, HEADINGS_SHOWN).join(', ')}
          {more > 0 && ` and ${more} more`}
        </p>
      )}
      <p className="mt-0.5 line-clamp-2 text-sc-fg-muted">{result.content.slice(0, 300)}</p>
    </ResultRow>
  );
}

export function DocResult({ result }: { result: RAGChunkResult | RAGPageResult }) {
  return 'chunk_id' in result ? <DocPassage result={result} /> : <DocPage result={result} />;
}
