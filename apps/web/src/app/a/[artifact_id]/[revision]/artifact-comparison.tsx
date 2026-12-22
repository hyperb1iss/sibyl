import { useMemo, useState } from 'react';
import { Button } from '@/components/ui/button';
import { ArrowRight, RefreshCw } from '@/components/ui/icons';
import { type ArtifactRevision, isVisibleTo } from '@/lib/api/artifacts';
import type { AuthMeResponse } from '@/lib/api/auth';
import { useArtifact } from '@/lib/hooks/artifacts';

export function ArtifactComparison({
  current,
  me,
}: {
  current: ArtifactRevision;
  me: AuthMeResponse;
}) {
  const { snapshot } = useArtifact(current.artifact_id, current.revision - 1, me);
  if (snapshot.isPending || snapshot.fetchStatus !== 'idle') {
    return <output aria-busy="true">Loading previous revision...</output>;
  }
  if (
    snapshot.isError ||
    !snapshot.isFetchedAfterMount ||
    !isVisibleTo(snapshot.data, me.user.id)
  ) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-3 py-4">
        <p className="text-sc-fg-secondary">Previous revision unavailable</p>
        <Button
          variant="secondary"
          icon={<RefreshCw width={16} height={16} />}
          onClick={() => snapshot.refetch()}
        >
          Try again
        </Button>
      </div>
    );
  }

  return <RevisionDiff previous={snapshot.data} current={current} />;
}

interface Line {
  before?: number;
  after?: number;
  text: string;
}

function compareLines(previous: string, current: string) {
  const oldLines = previous.split('\n');
  const newLines = current.split('\n');
  const lines: Line[] = [];
  let i = 0;
  let j = 0;
  let added = 0;
  let removed = 0;

  function keep() {
    lines.push({ text: oldLines[i], before: ++i, after: ++j });
  }
  while (i < oldLines.length && oldLines[i] === newLines[j]) keep();
  let end = oldLines.length;
  let nextEnd = newLines.length;
  while (end > i && nextEnd > j && oldLines[end - 1] === newLines[nextEnd - 1]) {
    end--;
    nextEnd--;
  }

  // Align the changed middle by longest common subsequence. For large rewrites
  // show the entire replacement instead of allocating a quadratic matrix.
  const start = i;
  const width = nextEnd - start + 1;
  const size = (end - start + 1) * width;
  const matches = size <= 2_000_000 ? new Uint32Array(size) : null;
  const offset = (a: number, b: number) => (a - start) * width + b - start;
  if (matches) {
    for (let a = end - 1; a >= start; a--) {
      for (let b = nextEnd - 1; b >= start; b--) {
        const k = offset(a, b);
        matches[k] =
          oldLines[a] === newLines[b]
            ? matches[k + width + 1] + 1
            : Math.max(matches[k + width], matches[k + 1]);
      }
    }
  }
  while (i < end || j < nextEnd) {
    const k = offset(i, j);
    if (i < end && j < nextEnd && oldLines[i] === newLines[j]) {
      keep();
    } else if (j === nextEnd || (i < end && (!matches || matches[k + width] >= matches[k + 1]))) {
      lines.push({ text: oldLines[i], before: ++i });
      removed++;
    } else {
      lines.push({ text: newLines[j], after: ++j });
      added++;
    }
  }
  while (i < oldLines.length) keep();
  return { lines, added, removed };
}

function RevisionDiff({
  previous,
  current,
}: {
  previous: ArtifactRevision;
  current: ArtifactRevision;
}) {
  const [changesOnly, setChangesOnly] = useState(false);
  const { lines, added, removed } = useMemo(
    () => compareLines(previous.content, current.content),
    [previous.content, current.content]
  );
  const changed = added + removed > 0;

  return (
    <div className="space-y-4 text-sm">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <h2 className="inline-flex items-center gap-2 font-semibold">
          Revision {previous.revision}
          <ArrowRight width={16} height={16} aria-hidden="true" />
          <span className="sr-only">to revision </span>
          {current.revision}
        </h2>
        {changed && (
          <>
            <span className="font-mono text-sc-green">+{added}</span>
            <span className="font-mono text-sc-red">-{removed}</span>
            <label className="inline-flex items-center gap-2 text-sc-fg-secondary sm:ml-auto">
              <input
                type="checkbox"
                className="accent-sc-cyan"
                checked={changesOnly}
                onChange={event => setChangesOnly(event.target.checked)}
              />
              Changes only
            </label>
          </>
        )}
      </div>
      {previous.title !== current.title && (
        <p className="wrap-anywhere">
          Title <del className="text-sc-red">{previous.title}</del>{' '}
          <ins className="text-sc-green">{current.title}</ins>
        </p>
      )}
      {!changed ? (
        <p className="text-sc-fg-secondary">No changes to the document text.</p>
      ) : (
        <div className="grid grid-cols-[auto_auto_auto_1fr] rounded-lg border border-sc-fg-subtle/30 font-mono leading-6">
          {lines.map(({ before, after, text }, index) => {
            const sign = !before ? '+' : !after ? '-' : '';
            if (!sign && changesOnly) return null;
            const tone =
              sign === '+'
                ? 'bg-sc-green/10 text-sc-green'
                : sign === '-'
                  ? 'bg-sc-red/10 text-sc-red'
                  : 'text-sc-fg-secondary';
            return (
              <div key={index} className={`col-span-full grid grid-cols-subgrid py-0.5 ${tone}`}>
                <span className="px-2 text-right text-sc-fg-muted select-none">{before}</span>
                <span className="px-2 text-right text-sc-fg-muted select-none">{after}</span>
                <span className="px-2 select-none">{sign}</span>
                <span className="pr-2 whitespace-pre-wrap wrap-anywhere">{text}</span>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
