import Link from 'next/link';
import { KindHex } from '@/components/ui/kind-hex';
import type { RelatedEntitySummary } from '@/lib/api/graph';
import { entityHref, getEntityLabel } from '@/lib/constants/entities';
import { relationshipPhrase } from './relationship-phrase';

interface RelatedEntitiesSectionProps {
  entityId: string;
  entityName: string;
  entityType: string;
  related: RelatedEntitySummary[];
  maxItems?: number;
  title?: string;
  /** Off where the page already has its own way into the graph. */
  graphLink?: boolean;
}

/** What something is connected to, one row each, saying how where that is known. */
export function RelatedEntitiesSection({
  entityId,
  entityName,
  related,
  maxItems = 5,
  title = 'connected to',
  graphLink = true,
}: RelatedEntitiesSectionProps) {
  if (related.length === 0) return null;

  const shown = related.slice(0, maxItems);
  const hidden = related.length - shown.length;

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-baseline justify-between gap-x-8 gap-y-1">
        <h2 className="text-title">{title}</h2>
        {(graphLink || hidden > 0) && (
          <Link
            href={`/graph?selected=${entityId}`}
            aria-label={`See what ${entityName} is connected to in the graph`}
            className="text-lg text-sc-fg-muted underline underline-offset-4 hover:text-sc-fg-primary"
          >
            {hidden > 0 ? `${hidden} more in the graph` : 'see it in the graph'}
          </Link>
        )}
      </div>
      <ul className="grid gap-1 lg:grid-cols-2">
        {shown.map(item => {
          const phrase = relationshipPhrase(item);
          return (
            <li key={`${item.relationship}-${item.direction}-${item.id}`} className="min-w-0">
              <Link
                href={entityHref(item.id, item.entity_type)}
                className="flex h-full min-h-18 items-center gap-4.5 bg-sc-bg-elevated px-5 py-3 transition-colors duration-100 hover:bg-sc-bg-surface"
              >
                <KindHex type={item.entity_type} labelled={false} />
                <span className="min-w-0">
                  <span className="line-clamp-2 text-lg leading-tight font-semibold font-wide break-words">
                    {phrase && <span className="font-normal text-sc-fg-muted">{phrase} </span>}
                    {item.name}
                  </span>
                  <span className="mt-0.5 block text-sc-fg-muted">
                    {getEntityLabel(item.entity_type)}
                  </span>
                </span>
              </Link>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
