'use client';

import Link from 'next/link';
import type { ReactNode } from 'react';
import { RelativeTime } from '@/components/net/net-primitives';
import type { SourceImportStatusResponse } from '@/lib/api/memory';
import { formatDateTime } from '@/lib/constants/formatting';
import { Disclosure, Facts } from './disclosure';
import { importTitle } from './import-kinds';
import { importHeadline, importParts } from './import-progress';
import { readersOf } from './memory-words';

const SHOWN = 20;

/** Records can carry senders, subjects and message text; only these keys never do. */
const SAFE_RECORD_KEYS = new Set([
  'adapter_record_id',
  'source_uri',
  'reason',
  'error',
  'message',
  'code',
  'type',
]);

const REASONS: Record<string, string> = {
  duplicate_dedupe_key: 'already here',
  message_fetch_failed: "couldn't be fetched",
  message_parse_failed: "couldn't be read",
  source_record_superseded: 'replaced by a newer copy',
};

const NOTES: Partial<Record<SourceImportStatusResponse['status'], string>> = {
  failed: 'It stopped before the end. You can carry on from there.',
  paused: 'There is more to read. If this stands still, carry on from here.',
};

function safeText(item: Record<string, unknown>): { what: string; where: string } {
  const safe = Object.fromEntries(
    Object.entries(item).filter(
      ([key, value]) =>
        SAFE_RECORD_KEYS.has(key) && (typeof value === 'string' || typeof value === 'number')
    )
  );
  const reason = String(
    safe.reason ?? safe.message ?? safe.error ?? safe.code ?? safe.type ?? 'no reason given'
  );
  return {
    what: REASONS[reason] ?? reason.replace(/_/g, ' '),
    where: String(safe.adapter_record_id ?? safe.source_uri ?? ''),
  };
}

function Records({ items }: { items: Record<string, unknown>[] }) {
  return (
    <ul className="flex flex-col gap-3">
      {items.slice(0, SHOWN).map((item, index) => {
        const { what, where } = safeText(item);
        return (
          <li key={`${where}-${index}`} className="[overflow-wrap:anywhere]">
            <span className="font-semibold">{what}</span>
            {where && <span className="ml-3 font-mono text-sm text-sc-fg-muted">{where}</span>}
          </li>
        );
      })}
      {items.length > SHOWN && (
        <li className="text-sc-fg-muted">
          and {(items.length - SHOWN).toLocaleString('en-US')} more
        </li>
      )}
    </ul>
  );
}

/** How one import is going, with what became of everything it has read. */
export function SourceImportProgress({
  status,
  actions,
}: {
  status: SourceImportStatusResponse;
  actions?: ReactNode;
}) {
  const parts = importParts(status);
  const moving = status.status === 'pending' || status.status === 'running';
  const waiting = status.progress.extraction_pending_count;
  const name = status.source_identity?.split(/[\\/]/).filter(Boolean).at(-1);
  const readers = readersOf(status.target_memory_scope ?? 'private');

  return (
    <div>
      <h1 className="text-display" aria-live="polite">
        {importHeadline(status)}
      </h1>
      <p className="mt-4 mb-8 max-w-[44em] text-lg text-sc-fg-muted [overflow-wrap:anywhere]">
        From{' '}
        {name ? (
          <span className="font-semibold text-sc-fg-primary">{name}</span>
        ) : (
          importTitle(status.adapter_name)
        )}
        , for {readers} to read. {NOTES[status.status]}
      </p>

      <div aria-hidden="true" className="flex h-20 gap-1">
        {parts.map(part => (
          <span
            key={part.key}
            className={`min-w-2 ${part.fill}`}
            style={{ flexGrow: part.count, flexBasis: 0 }}
          />
        ))}
        {(moving || parts.length === 0) && (
          <span
            className={`min-w-14 bg-sc-bg-surface ${moving ? 'animate-pulse' : ''} ${parts.length === 0 ? 'flex-1' : 'flex-[0_0_12%]'}`}
          />
        )}
      </div>
      <ul className="mt-4 flex flex-wrap gap-x-12 gap-y-3">
        {parts.map(part => (
          <li key={part.key} className="flex items-baseline gap-2.5 text-lg">
            <span aria-hidden="true" className={`hex w-4 self-center ${part.fill}`} />
            <span className="text-2xl font-extrabold font-widest">
              {part.count.toLocaleString('en-US')}
            </span>
            {part.words}
          </li>
        ))}
      </ul>
      {waiting > 0 && (
        <p className="mt-4 text-lg text-sc-fg-muted">
          {waiting === 1
            ? 'One attachment is still waiting to be read.'
            : `${waiting.toLocaleString('en-US')} attachments are still waiting to be read.`}
        </p>
      )}

      {actions && <div className="mt-8 flex flex-wrap items-center gap-x-7 gap-y-2">{actions}</div>}

      <div className="mt-12 flex flex-col gap-1">
        {status.errors.length > 0 && (
          <Disclosure label="what failed">
            <Records items={status.errors} />
          </Disclosure>
        )}
        {status.skipped_records.length > 0 && (
          <Disclosure label="what was left out">
            <Records items={status.skipped_records} />
          </Disclosure>
        )}
        <Disclosure label="details">
          <Facts
            rows={[
              { label: 'kind', value: importTitle(status.adapter_name) },
              {
                label: 'read by',
                value: [status.adapter_name, status.adapter_version].filter(Boolean).join(' '),
                mono: true,
              },
              { label: 'place', value: status.source_identity, mono: true },
              { label: 'version', value: status.source_version, mono: true },
              { label: 'scope key', value: status.target_scope_key, mono: true },
              { label: 'privacy', value: status.privacy_class },
              {
                label: 'attachments kept',
                value:
                  status.progress.attachment_count > 0 &&
                  status.progress.attachment_count.toLocaleString('en-US'),
              },
              { label: 'started', value: formatDateTime(status.created_at) },
              { label: 'last news', value: <RelativeTime iso={status.updated_at} /> },
              {
                label: 'finished',
                value: status.completed_at && formatDateTime(status.completed_at),
              },
              { label: 'import ID', value: status.import_id, mono: true },
              {
                label: 'repeats',
                value: status.duplicate_dedupe_keys.slice(0, SHOWN).join(', '),
                mono: true,
              },
              {
                label: 'notes made',
                value: status.raw_memory_ids.length > 0 && (
                  <span className="flex flex-col items-start gap-1">
                    {status.raw_memory_ids.slice(0, SHOWN).map(id => (
                      <Link
                        key={id}
                        href={`/memory/sources/${encodeURIComponent(id)}`}
                        className="font-mono text-sm underline underline-offset-4 hover:text-sc-fg-primary"
                      >
                        {id}
                      </Link>
                    ))}
                    {status.raw_memory_ids.length > SHOWN && (
                      <span>
                        and {(status.raw_memory_ids.length - SHOWN).toLocaleString('en-US')} more
                      </span>
                    )}
                  </span>
                ),
              },
            ]}
          />
        </Disclosure>
      </div>
    </div>
  );
}
