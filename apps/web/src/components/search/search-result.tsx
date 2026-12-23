import { RelativeTime } from '@/components/net/net-primitives';
import { getEntityFill, getEntityLabel } from '@/lib/constants/entities';
import { getSearchResultHref } from '@/lib/search-links';
import { Highlighted, ResultRow } from './result-row';

interface SearchResult {
  id: string;
  type: string;
  name: string;
  content?: string | null;
  url?: string | null;
  result_origin?: 'graph' | 'document' | 'raw_memory';
  metadata?: Record<string, unknown>;
}

interface SearchResultCardProps {
  result: SearchResult;
  /** Who saved it, when we know them by name. */
  author?: string | undefined;
  /** The project it belongs to. */
  project?: string | undefined;
}

function text(value: unknown): string | undefined {
  return typeof value === 'string' && value ? value : undefined;
}

export function SearchResultCard({ result, author, project }: SearchResultCardProps) {
  const { content, metadata } = result;
  const savedAt =
    text(metadata?.created_at) ?? text(metadata?.added_at) ?? text(metadata?.updated_at);
  const isDocument = result.result_origin === 'document';

  return (
    <ResultRow
      label={isDocument ? 'docs' : getEntityLabel(result.type)}
      fill={getEntityFill(result.type)}
      title={result.name}
      href={getSearchResultHref(result)}
      url={result.url ?? null}
      aside={
        (project || author || savedAt) && (
          <>
            {project && <p className="font-semibold text-sc-fg-primary">{project}</p>}
            {(author || savedAt) && (
              <p>
                {author && `${author}${savedAt ? ', ' : ''}`}
                {savedAt && <RelativeTime iso={savedAt} />}
              </p>
            )}
          </>
        )
      }
    >
      {content && content.trim() !== result.name.trim() && (
        <p className="mt-0.5 line-clamp-2 text-sc-fg-muted">
          <Highlighted value={content} />
        </p>
      )}
    </ResultRow>
  );
}
