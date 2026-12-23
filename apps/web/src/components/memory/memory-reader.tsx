'use client';

import { usePathname, useSearchParams } from 'next/navigation';
import { useEffect, useMemo, useState } from 'react';
import { useCaptureMemory } from '@/components/layout/capture-memory-context';
import { RelativeTime } from '@/components/net/net-primitives';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
import type { Entity } from '@/lib/api';
import { failureReason } from '@/lib/api/failure-reason';
import {
  entityHref,
  getEntityColorVar,
  getEntityFill,
  getEntityLabel,
  isMemoryType,
} from '@/lib/constants/entities';
import { useEntities, useEntity, useProjects } from '@/lib/hooks';
import { useTeamActivity } from '@/lib/hooks/activity';
import { useFollowPick } from '@/lib/hooks/follow-pick';
import { useProjectFilters } from '@/lib/project-context';
import { MemoryArticle } from './memory-article';
import { MemoryReaderSkeleton } from './memory-reader-skeleton';

const PAGE = 50;
/** The most the server hands over at once. */
const PAGE_MAX = 200;

function Row({
  memory,
  projectName,
  selected,
  href,
  onOpen,
}: {
  memory: Entity;
  projectName?: string;
  selected: boolean;
  href: string;
  onOpen: () => void;
}) {
  const savedAt = memory.created_at ?? memory.updated_at;
  return (
    <a
      id={`memory-${memory.id}`}
      href={href}
      aria-current={selected || undefined}
      onClick={event => {
        // Leave new tabs and windows to the browser.
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        onOpen();
      }}
      className={`flex min-h-20 items-center gap-4.5 px-5 py-3 -outline-offset-3 transition-colors duration-100 ${
        selected
          ? `${getEntityFill(memory.entity_type)} max-lg:bg-sc-bg-elevated max-lg:text-sc-fg-primary`
          : 'bg-sc-bg-elevated hover:bg-sc-bg-surface'
      }`}
    >
      <span
        aria-hidden="true"
        className={`hex w-6 shrink-0 ${selected ? 'lg:bg-fill-ink!' : ''}`}
        style={{ backgroundColor: getEntityColorVar(memory.entity_type) }}
      />
      <span className="min-w-0">
        <span className="line-clamp-2 text-lg leading-tight text-pretty font-semibold font-wide break-words">
          {memory.name}
        </span>
        <span
          className={`mt-0.5 block text-[0.9375rem] ${
            selected ? 'max-lg:text-sc-fg-muted' : 'text-sc-fg-muted'
          }`}
        >
          {getEntityLabel(memory.entity_type)}
          {projectName && ` in ${projectName}`}
          {savedAt && (
            <>
              , <RelativeTime iso={savedAt} />
            </>
          )}
        </span>
      </span>
    </a>
  );
}

/** What the team knows, newest first: a list on the left, the memory itself on the right. */
export function MemoryReader() {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const pickedId = searchParams.get('id');
  const [pageSize, setPageSize] = useState(PAGE);
  const { openCaptureMemory } = useCaptureMemory();
  const projectIds = useProjectFilters();
  const { data, isLoading, isPlaceholderData, error } = useEntities({
    project_ids: projectIds,
    page_size: pageSize,
    sort_by: 'created_at',
    sort_order: 'desc',
  });
  const { data: projectsData } = useProjects();
  const { data: activity } = useTeamActivity({ window: '30d', projectIds });

  const memories = useMemo(
    () => (data?.entities ?? []).filter(entity => isMemoryType(entity.entity_type)),
    [data]
  );
  const projectNames = useMemo(
    () => new Map((projectsData?.entities ?? []).map(project => [project.id, project.name])),
    [projectsData]
  );
  const authorNames = useMemo(
    () => new Map((activity?.people ?? []).map(person => [person.user_id, person.name])),
    [activity]
  );

  const selectedId = pickedId ?? memories[0]?.id ?? '';
  const listed = memories.find(memory => memory.id === selectedId);
  // The list row draws the article at once; the full record fills in what it
  // is connected to.
  const { data: full, error: openError, refetch: openAgain } = useEntity(selectedId);
  const loaded = full?.id === selectedId;
  const memory = loaded ? full : listed;

  const topRef = useFollowPick(pickedId, 'memory-');

  // The list comes with tasks and projects mixed in. When those fill a whole
  // page, look further back instead of showing an empty list.
  const older = data !== undefined && data.total > data.entities.length;
  const lookingFurther = older && memories.length === 0 && pageSize < PAGE_MAX;
  useEffect(() => {
    if (lookingFurther && !isPlaceholderData) setPageSize(Math.min(pageSize * 2, PAGE_MAX));
  }, [lookingFurther, isPlaceholderData, pageSize]);

  const hrefFor = (id: string | null) => {
    const params = new URLSearchParams(searchParams);
    if (id) params.set('id', id);
    else params.delete('id');
    const query = params.toString();
    return query ? `${pathname}?${query}` : pathname;
  };
  const open = (id: string | null) => {
    window.history.pushState(null, '', hrefFor(id));
  };

  if (error) return <ErrorState title="Couldn't load memories" message={failureReason(error)} />;

  if (isLoading) return <MemoryReaderSkeleton />;

  if (memories.length === 0 && !pickedId && !older) {
    return (
      <div className="bg-sc-bg-elevated px-6.5 py-12">
        <h1 className="text-title">nothing saved here yet.</h1>
        <p className="mt-2 max-w-[34em] text-lg text-sc-fg-muted">
          Decisions, gotchas and how-tos land here as your agents find them. You can save one
          yourself too.
        </p>
        <Button className="mt-5" onClick={() => openCaptureMemory('memory')}>
          save a memory
        </Button>
      </div>
    );
  }

  return (
    <div className="flex items-start gap-1">
      <nav
        aria-label="Memories"
        className={`min-w-0 flex-[1_1_0] flex-col gap-1 ${pickedId ? 'hidden lg:flex' : 'flex'}`}
      >
        {memories.map(item => (
          <Row
            key={item.id}
            memory={item}
            projectName={projectNames.get(String(item.metadata?.project_id ?? ''))}
            selected={item.id === selectedId}
            href={hrefFor(item.id)}
            onOpen={() => open(item.id)}
          />
        ))}
        {older &&
          (pageSize < PAGE_MAX ? (
            <button
              type="button"
              disabled={isPlaceholderData}
              onClick={() => setPageSize(size => Math.min(size * 2, PAGE_MAX))}
              className="min-h-14 bg-sc-bg-elevated px-5 text-left text-lg font-semibold transition-colors duration-100 hover:bg-sc-bg-surface"
            >
              {isPlaceholderData ? 'loading…' : 'show older ones'}
            </button>
          ) : (
            <a
              href="/entities"
              className="flex min-h-14 items-center bg-sc-bg-elevated px-5 text-lg font-semibold hover:bg-sc-bg-surface"
            >
              browse the rest
            </a>
          ))}
      </nav>

      <div
        className={`min-w-0 flex-[1.7_1_0] lg:sticky lg:top-header lg:h-[calc(100dvh-13rem)] lg:min-h-120 lg:overflow-y-auto ${
          pickedId ? '' : 'hidden lg:block'
        }`}
      >
        <div ref={topRef} />
        {pickedId && (
          <button
            type="button"
            onClick={() => open(null)}
            className="mb-1 flex min-h-13 w-full items-center bg-sc-bg-elevated px-5 text-lg font-semibold lg:hidden"
          >
            all memories
          </button>
        )}
        {memory ? (
          <MemoryArticle
            key={memory.id}
            memory={memory}
            projectName={projectNames.get(String(memory.metadata?.project_id ?? ''))}
            authorName={authorNames.get(String(memory.metadata?.created_by ?? ''))}
            detailHref={entityHref(memory.id, memory.entity_type)}
            partial={!loaded}
            onDeleted={() => open(null)}
          >
            {!loaded && openError && (
              <div role="alert" className="bg-sc-bg-elevated px-6.5 py-5 text-lg">
                <p>The rest of this memory didn't load. {failureReason(openError)}</p>
                <Button className="mt-3" onClick={() => void openAgain()}>
                  try again
                </Button>
              </div>
            )}
          </MemoryArticle>
        ) : (
          <div className="flex min-h-full items-center bg-sc-bg-elevated px-6.5 py-12 text-lg text-sc-fg-muted">
            {!selectedId && !lookingFurther
              ? 'the newest things here are all tasks and projects. your memories are further back.'
              : openError
                ? "That memory isn't here any more."
                : 'opening it…'}
          </div>
        )}
      </div>
    </div>
  );
}
