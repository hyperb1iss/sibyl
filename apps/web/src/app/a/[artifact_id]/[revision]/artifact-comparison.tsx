import { useMemo, useState } from 'react';
import { Button } from '@/components/ui/button';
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
    return (
      <output className="block h-64 animate-pulse bg-sc-bg-elevated" aria-busy="true">
        <span className="sr-only">Loading previous revision...</span>
      </output>
    );
  }
  if (
    snapshot.isError ||
    !snapshot.isFetchedAfterMount ||
    !isVisibleTo(snapshot.data, me.user.id)
  ) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-4 bg-sc-bg-elevated px-6 py-6">
        <p className="text-lg">Previous revision unavailable</p>
        <Button variant="secondary" className="lowercase" onClick={() => snapshot.refetch()}>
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
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
        <h2 className="text-title">
          revision {previous.revision} to {current.revision}
        </h2>
        {changed && (
          <>
            <p className="flex gap-1 font-bold text-fill-ink tabular-nums">
              <span className="bg-fill-green px-3 py-1">+{added}</span>
              <span className="bg-fill-red px-3 py-1">-{removed}</span>
            </p>
            <label className="inline-flex min-h-11 cursor-pointer items-center gap-3 text-lg sm:ml-auto">
              <input
                type="checkbox"
                className="size-5 accent-fill-magenta"
                checked={changesOnly}
                onChange={event => setChangesOnly(event.target.checked)}
              />
              <span className="lowercase">Changes only</span>
            </label>
          </>
        )}
      </div>
      {previous.title !== current.title && (
        <p className="text-lg wrap-anywhere">
          Title <del className="text-sc-red">{previous.title}</del>{' '}
          <ins className="font-semibold text-sc-green no-underline">{current.title}</ins>
        </p>
      )}
      {!changed ? (
        <p className="bg-sc-bg-elevated px-6 py-8 text-lg text-sc-fg-muted">
          No changes to the document text.
        </p>
      ) : (
        <div className="grid grid-cols-[auto_auto_auto_1fr] bg-sc-bg-elevated font-mono text-sm leading-7">
          {lines.map(({ before, after, text }, index) => {
            const sign = !before ? '+' : !after ? '-' : '';
            if (!sign && changesOnly) return null;
            const gutter = `px-2 text-right select-none ${
              sign === '+'
                ? 'bg-fill-green font-bold text-fill-ink'
                : sign === '-'
                  ? 'bg-fill-red font-bold text-fill-ink'
                  : 'text-sc-fg-muted'
            }`;
            return (
              <div
                key={index}
                className={`col-span-full grid grid-cols-subgrid ${sign ? 'bg-sc-bg-highlight' : ''}`}
              >
                <span className={gutter}>{before}</span>
                <span className={gutter}>{after}</span>
                <span className={gutter}>{sign}</span>
                <span className="px-4 whitespace-pre-wrap wrap-anywhere">{text}</span>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
