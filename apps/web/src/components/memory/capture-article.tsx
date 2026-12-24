import Link from 'next/link';
import { MetadataFields } from '@/components/entities/metadata-fields';
import { RelativeTime } from '@/components/net/net-primitives';
import { EntityIcon } from '@/components/ui/entity-icon';
import { isNotFound } from '@/lib/api/errors';
import { failureReason } from '@/lib/api/failure-reason';
import type { RawCapture } from '@/lib/api/memory';
import { formatDateTime } from '@/lib/constants/formatting';
import { useEntity } from '@/lib/hooks/graph';
import { useOrgRole } from '@/lib/permissions';
import { wasCorrected } from './correction-actions';
import { ARTICLE_INSET, Disclosure, Facts } from './disclosure';
import {
  cameFrom,
  captureFill,
  captureKind,
  captureLabel,
  captureTitle,
  noteBehind,
  readersOf,
  textAfterTitle,
  utcTime,
} from './memory-words';
import { SourceCorrectionDialog } from './source-correction-dialog';

const ACTION =
  'inline-flex min-h-12 items-center bg-fill-ink px-5.5 font-semibold text-fill-paper transition-colors duration-100 hover:bg-fill-slate';

const RAW_NOTE = 'raw_memory';

const STATE_WORDS: Record<string, string> = {
  archived: 'archived',
  deferred: 'put off',
  promoted: 'became a memory',
};

const AUTOMATION: Record<string, string> = {
  exception: "Sibyl couldn't work this one out, so it left it alone.",
  auto_promote: 'Sibyl decided by itself to make this a memory.',
  skip: 'Sibyl read this and left it as a note.',
};

/** One raw note: what someone or something said, word for word. */
export function CaptureArticle({
  capture,
  authorName,
  projectName,
}: {
  capture: RawCapture;
  authorName?: string;
  projectName?: string;
}) {
  const savedAt = utcTime(capture.created_at);
  const text = textAfterTitle(capture.title, capture.raw_content);
  const readers = readersOf(capture.memory_scope);
  const state = STATE_WORDS[capture.review_state];
  const outcome = capture.metadata.autonomy_outcome;
  const automation = typeof outcome === 'string' ? AUTOMATION[outcome] : undefined;
  // This is often a copy that only its writer sees. While its memory exists,
  // correct the note the memory names, because that is what agents recall. A
  // memory without one is the thing to delete, and its own page does that.
  const { metadata, content_redacted: hidden } = capture;
  const memoryId = capture.entity_type === RAW_NOTE ? null : capture.entity_id;
  const { data, error, refetch } = useEntity(memoryId ?? '');
  const gone = !memoryId || isNotFound(error);
  const memory = gone ? undefined : data;
  const note = gone || hidden ? capture.id : memory && noteBehind(memory);
  const role = useOrgRole();
  const mayInspect = role === 'owner' || role === 'admin';

  return (
    <article className="flex min-h-full flex-col gap-1">
      <div
        className={`flex flex-1 flex-col gap-6 pt-8 pb-9 ${ARTICLE_INSET} ${captureFill(capture)}`}
      >
        <p className="flex items-center gap-2.5 text-lg leading-snug font-semibold">
          <EntityIcon type={captureKind(capture)} size={24} className="shrink-0" />
          <span className="min-w-0">
            {captureLabel(capture)}
            {projectName && ` in ${projectName}`}
            {state && `, ${state}`}
          </span>
        </p>
        <h2 className="text-[clamp(1.625rem,2.6vw,2.375rem)] leading-[1.08] font-extrabold text-balance break-words">
          {captureTitle(capture)}
        </h2>
        <dl className="mt-auto flex flex-wrap gap-x-14 gap-y-5 pt-4">
          <div>
            <dt className="font-bold">saved by</dt>
            <dd>
              {authorName && `${authorName}, `}
              <RelativeTime iso={savedAt} />
            </dd>
          </div>
          {capture.capture_surface && (
            <div>
              <dt className="font-bold">came from</dt>
              <dd>{cameFrom(capture.capture_surface)}</dd>
            </div>
          )}
          {readers && (
            <div>
              <dt className="font-bold">who can read it</dt>
              <dd>{readers}</dd>
            </div>
          )}
        </dl>
        {automation && <p className="text-lg font-semibold">{automation}</p>}
        <div className="flex flex-wrap gap-1">
          {capture.entity_id && !hidden && !isNotFound(error) && (
            <Link href={`/entities/${capture.entity_id}`} className={ACTION}>
              open the memory it became
            </Link>
          )}
          {note && (
            <SourceCorrectionDialog
              key={note}
              sourceId={note}
              corrected={
                note === capture.id &&
                wasCorrected(metadata.lifecycle_state, metadata.lifecycle_flags)
              }
              copied={note !== capture.id || Boolean(metadata.projected_capture_id)}
              label={captureTitle(capture)}
              className={ACTION}
            />
          )}
          {mayInspect && (
            <Link
              href={`/memory/sources/${encodeURIComponent(note ?? capture.id)}`}
              className={ACTION}
            >
              {hidden ? 'see what happened' : 'its history'}
            </Link>
          )}
        </div>
        {error && !gone && !memory && (
          <div role="alert" className="text-lg font-semibold">
            <p>The memory it became didn't load. {failureReason(error)}</p>
            <button type="button" onClick={() => void refetch()} className={`${ACTION} mt-3`}>
              try again
            </button>
          </div>
        )}
      </div>
      {text && (
        <p
          className={`bg-sc-bg-elevated py-8 text-lg whitespace-pre-wrap [overflow-wrap:anywhere] ${ARTICLE_INSET}`}
        >
          {text}
        </p>
      )}
      <Disclosure label="details" inset={ARTICLE_INSET}>
        <Facts
          rows={[
            { label: 'ID', value: capture.id, mono: true },
            { label: 'memory ID', value: capture.entity_id, mono: true },
            { label: 'saved', value: formatDateTime(savedAt) },
            { label: 'saved by', value: capture.created_by_user_id, mono: true },
            { label: 'tags', value: capture.tags.join(', ') },
          ]}
        />
        {Object.keys(capture.metadata).length > 0 && (
          <div className="mt-8">
            <h3 className="mb-3 text-xl font-bold font-wide">metadata</h3>
            <MetadataFields metadata={capture.metadata} />
          </div>
        )}
      </Disclosure>
    </article>
  );
}
