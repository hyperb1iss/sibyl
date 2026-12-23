import { formatDateTime } from '@/lib/constants/formatting';

interface MetadataFieldsProps {
  metadata: Record<string, unknown>;
}

const ISO_DATE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;

function isScalar(value: unknown): value is string | number | boolean {
  return typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean';
}

function formatScalar(value: string | number | boolean): string {
  if (typeof value === 'string' && ISO_DATE.test(value)) {
    const parsed = new Date(value);
    if (!Number.isNaN(parsed.getTime())) return formatDateTime(parsed);
  }
  if (typeof value === 'boolean') return value ? 'yes' : 'no';
  return String(value);
}

function labelFor(key: string): string {
  return key.replace(/^_+/, '').replace(/[_-]+/g, ' ');
}

/**
 * Metadata as readable fields instead of a JSON dump. Scalars render as
 * label/value rows (dates humanized), nested values render compact, and the
 * verbatim JSON stays one click away for anyone who needs the exact bytes.
 * Keys prefixed with an underscore are internal bookkeeping and sort to the end.
 */
export function MetadataFields({ metadata }: MetadataFieldsProps) {
  const keys = Object.keys(metadata).sort((a, b) => {
    const aInternal = a.startsWith('_');
    const bInternal = b.startsWith('_');
    if (aInternal !== bInternal) return aInternal ? 1 : -1;
    return a.localeCompare(b);
  });

  if (keys.length === 0) return null;

  return (
    <div>
      <dl className="flex flex-col gap-3">
        {keys.map(key => {
          const value = metadata[key];
          return (
            <div key={key} className="flex min-w-0 flex-col gap-x-6 sm:flex-row">
              <dt className="shrink-0 font-semibold break-words sm:w-44">{labelFor(key)}</dt>
              <dd className="min-w-0 flex-1 text-sc-fg-muted [overflow-wrap:anywhere]">
                {value === null || value === undefined || value === '' ? (
                  'none'
                ) : isScalar(value) ? (
                  formatScalar(value)
                ) : (
                  <code className="block max-h-40 overflow-auto bg-sc-bg-highlight px-3 py-2 font-mono text-sm whitespace-pre-wrap">
                    {JSON.stringify(value, null, 1)}
                  </code>
                )}
              </dd>
            </div>
          );
        })}
      </dl>
      <details className="mt-3">
        <summary className="flex min-h-11 w-fit cursor-pointer items-center font-semibold text-sc-fg-muted hover:text-sc-fg-primary">
          raw JSON
        </summary>
        <pre className="mt-1 overflow-x-auto bg-sc-bg-highlight p-4 font-mono text-sm whitespace-pre-wrap text-sc-fg-muted [overflow-wrap:anywhere]">
          {JSON.stringify(metadata, null, 2)}
        </pre>
      </details>
    </div>
  );
}
