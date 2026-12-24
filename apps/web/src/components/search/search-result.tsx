import { RelativeTime } from '@/components/net/net-primitives';
import { entityIcon } from '@/components/ui/entity-icon';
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
      icon={entityIcon(isDocument ? 'document' : result.type)}
      fill={getEntityFill(result.type)}
      title={result.name}
      href={getSearchResultHref(result)}
      url={result.url ?? null}
      aside={
        (project || author || savedAt) && (
          <>
            {project && <span>{project}</span>}
            {project && (author || savedAt) && ', '}
            {author && `${author}${savedAt ? ', ' : ''}`}
            {savedAt && <RelativeTime iso={savedAt} />}
          </>
        )
      }
    >
      {content && content.trim() !== result.name.trim() && (
        <p className="line-clamp-1 text-sc-fg-muted">
          <Highlighted value={content} />
        </p>
      )}
    </ResultRow>
  );
}
