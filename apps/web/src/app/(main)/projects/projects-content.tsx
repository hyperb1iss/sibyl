'use client';

import { usePathname, useSearchParams } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';
import { CreateProjectDialog } from '@/components/projects/create-project-dialog';
import { ProjectArticle } from '@/components/projects/project-article';
import { ProjectList } from '@/components/projects/project-list';
import {
  PROJECT_SORTS,
  type ProjectSort,
  projectItems,
  projectsHeadline,
  sortProjects,
} from '@/components/projects/project-state';
import { ProjectsSkeleton } from '@/components/projects/projects-skeleton';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { ProjectSummariesResponse, TaskListResponse } from '@/lib/api';
import { useProjectSummaries, useProjects } from '@/lib/hooks';
import { useClientPrefs } from '@/lib/storage';

interface ProjectsPrefs {
  sortBy: ProjectSort;
  showArchived: boolean;
}

export function ProjectsContent({
  initialProjects,
  initialProjectSummaries,
}: {
  initialProjects: TaskListResponse;
  initialProjectSummaries?: ProjectSummariesResponse;
}) {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const pickedId = searchParams.get('id');
  const [{ sortBy, showArchived }, setPrefs] = useClientPrefs<ProjectsPrefs>({
    key: 'projects:prefs',
    defaultValue: { sortBy: 'active', showArchived: false },
  });
  const [creating, setCreating] = useState(false);

  const { data, isLoading, error } = useProjects({ includeArchived: true }, initialProjects);
  const { data: summaries, isLoading: summariesLoading } =
    useProjectSummaries(initialProjectSummaries);

  const items = sortProjects(
    projectItems(data?.entities ?? [], summaries?.projects_summary),
    sortBy
  );
  const archivedCount = items.filter(item => item.archived).length;
  const listed = items.filter(
    item => showArchived || !item.archived || item.project.id === pickedId
  );
  const selected = pickedId ? items.find(item => item.project.id === pickedId) : listed[0];

  const pageRef = useRef<HTMLDivElement>(null);
  const lastPicked = useRef(pickedId);
  // Opening a project starts at its top. Where the list and the project take
  // turns on screen, going back returns to the row it was opened from.
  useEffect(() => {
    if (lastPicked.current === pickedId) return;
    const from = lastPicked.current;
    lastPicked.current = pickedId;
    if (pickedId) pageRef.current?.scrollIntoView?.();
    else document.getElementById(`project-${from}`)?.scrollIntoView?.({ block: 'center' });
  }, [pickedId]);

  const hrefFor = (id: string | null) => {
    const params = new URLSearchParams(searchParams);
    if (id) params.set('id', id);
    else params.delete('id');
    const query = params.toString();
    return query ? `${pathname}?${query}` : pathname;
  };
  const open = (id: string | null) => window.history.pushState(null, '', hrefFor(id));

  const createDialog = (
    <CreateProjectDialog isOpen={creating} onClose={() => setCreating(false)} onCreated={open} />
  );

  if (error) {
    return <ErrorState title="Couldn't load your projects" message={error.message} />;
  }
  if (isLoading || summariesLoading) return <ProjectsSkeleton />;

  if (items.length === 0) {
    return (
      <>
        <h1 className="text-display">no projects yet.</h1>
        <p className="mt-5 max-w-[34em] text-xl text-sc-fg-muted">
          A project holds the tasks and memories for one thing you're building, so every agent that
          works on it starts with what the last one learned.
        </p>
        <Button size="lg" className="mt-7" onClick={() => setCreating(true)}>
          start a project
        </Button>
        {createDialog}
      </>
    );
  }

  return (
    <div>
      <header
        className={`mb-8 flex flex-wrap items-end justify-between gap-x-8 gap-y-5 ${pickedId ? 'max-lg:mb-0' : ''}`}
      >
        <h1 className={`min-w-0 text-display text-balance ${pickedId ? 'max-lg:sr-only' : ''}`}>
          {projectsHeadline(items)}
        </h1>
        <div className={`flex flex-wrap gap-1 ${pickedId ? 'max-lg:hidden' : ''}`}>
          <Select
            value={sortBy}
            onValueChange={value => setPrefs(prefs => ({ ...prefs, sortBy: value as ProjectSort }))}
          >
            <SelectTrigger aria-label="Sort projects" className="w-auto! bg-sc-bg-elevated!">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {PROJECT_SORTS.map(({ value, label }) => (
                <SelectItem key={value} value={value}>
                  {label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button
            variant="secondary"
            className="bg-sc-bg-elevated!"
            onClick={() => setCreating(true)}
          >
            new project
          </Button>
        </div>
      </header>

      <div ref={pageRef} className="flex items-start gap-1">
        <nav
          aria-label="Projects"
          className={`min-w-0 flex-[1_1_0] flex-col gap-1 lg:sticky lg:top-0 lg:max-h-[calc(100dvh-5rem)] lg:overflow-y-auto ${pickedId ? 'hidden lg:flex' : 'flex'}`}
        >
          <ProjectList
            items={listed}
            selectedId={selected?.project.id}
            hrefFor={hrefFor}
            onOpen={open}
          />
          {archivedCount > 0 && (
            <button
              type="button"
              onClick={() => setPrefs(prefs => ({ ...prefs, showArchived: !showArchived }))}
              className="min-h-13 shrink-0 bg-sc-bg-elevated px-5 text-left text-lg font-semibold -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
            >
              {showArchived ? 'hide archived' : `show ${archivedCount} archived`}
            </button>
          )}
        </nav>

        <div className={`min-w-0 flex-[2.2_1_0] ${pickedId ? '' : 'hidden lg:block'}`}>
          {pickedId && (
            <button
              type="button"
              onClick={() => open(null)}
              className="mb-1 flex min-h-13 w-full items-center bg-sc-bg-elevated px-5 text-lg font-semibold lg:hidden"
            >
              all projects
            </button>
          )}
          {selected ? (
            <ProjectArticle
              key={selected.project.id}
              item={selected}
              onDeleted={() => open(null)}
            />
          ) : (
            <p className="bg-sc-bg-elevated px-6.5 py-12 text-lg">
              {pickedId
                ? "That project isn't here any more, or it isn't shared with you."
                : 'Everything here is archived. Show archived projects to open one.'}
            </p>
          )}
        </div>
      </div>
      {createDialog}
    </div>
  );
}
