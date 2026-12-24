'use client';

import Link from 'next/link';
import { type ReactNode, useState } from 'react';
import { toast } from 'sonner';
import { countOf } from '@/components/home/home-format';
import { VelocityBars } from '@/components/metrics/velocity-bars';
import { StatusTiles } from '@/components/tasks/status-bar';
import { TaskGroups, TaskRowsSkeleton } from '@/components/tasks/task-rows';
import { HEAD_ACTION, HeadIcon, WorkHead } from '@/components/tasks/work-head';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { EditPencil, ExternalLink, FolderKanban, STATUS_ICONS } from '@/components/ui/icons';
import { isMemoryType } from '@/lib/constants/entities';
import { withProjectsContext } from '@/lib/constants/navigation';
import { TASK_STATUS_CONFIG } from '@/lib/constants/tasks';
import {
  useDeleteEntity,
  useEntities,
  useEntity,
  useProjectMetrics,
  useTasks,
  useUpdateEntity,
} from '@/lib/hooks';
import { ProjectEdit, projectTechnologies, wordList } from './project-edit';
import { ProjectHex } from './project-hex';
import { ProjectPeople } from './project-people';
import { type ProjectItem, projectIconLabel, projectLine, projectState } from './project-state';

const SHOWN = 5;

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="pt-9">
      <h2 className="mb-4 text-title">{title}</h2>
      {children}
    </section>
  );
}

function Tasks({ projectId, total }: { projectId: string; total: number }) {
  const { data, isLoading, error } = useTasks({ project: projectId });
  const tasks = data?.entities ?? [];
  const board = withProjectsContext('/tasks', projectId);

  if (isLoading) {
    return (
      <div className="pt-9">
        <TaskRowsSkeleton />
      </div>
    );
  }
  if (error) {
    return (
      <p className="bg-sc-bg-elevated px-5 py-4 text-lg">
        The tasks didn't load. Refresh to try again.
      </p>
    );
  }
  if (total === 0 && tasks.length === 0) {
    return (
      <div className="bg-sc-bg-elevated px-6.5 py-10">
        <h2 className="text-title">nothing to do here yet.</h2>
        <p className="mt-2 max-w-[34em] text-lg text-sc-fg-muted">
          Add the first task, or let an agent add them as it works out what's needed.
        </p>
        <Link
          href={`${board}&new=1`}
          className="mt-5 inline-flex min-h-11 items-center bg-fill-magenta px-4.5 font-semibold font-wide text-fill-ink transition-colors duration-100 hover:bg-fill-magenta-bright"
        >
          add a task
        </Link>
      </div>
    );
  }
  return <TaskGroups tasks={tasks} cut={{ limit: SHOWN, board }} />;
}

function Finished({ projectId }: { projectId: string }) {
  const { data } = useProjectMetrics(projectId);
  const trend = data?.metrics?.velocity_trend ?? [];
  const finished = trend.reduce((sum, day) => sum + day.value, 0);
  // One busy day is a number, not a trend, and the done tile already says it.
  if (trend.filter(day => day.value > 0).length < 2) return null;
  return (
    <Section title={`${countOf(finished, 'task')} finished in ${trend.length} days`}>
      <VelocityBars data={trend} />
    </Section>
  );
}

/** One project: its state set large, then the work, then the people in it. */
export function ProjectArticle({ item, onDeleted }: { item: ProjectItem; onDeleted: () => void }) {
  const { stats, archived } = item;
  // The list cuts a description short. Editing that would lose the rest.
  const { data: full, error: openError } = useEntity(item.project.id);
  const loaded = full?.id === item.project.id;
  const project = loaded ? { ...item.project, description: full.description } : item.project;
  const [editing, setEditing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const update = useUpdateEntity();
  const remove = useDeleteEntity();
  const { data: saved } = useEntities({
    project_ids: [project.id],
    page_size: 50,
    sort_by: 'created_at',
    sort_order: 'desc',
  });
  const memories = (saved?.entities ?? []).filter(entity => isMemoryType(entity.entity_type));
  const state = projectState(item);
  const fill = TASK_STATUS_CONFIG[state.status].bgClass;
  const repo = project.metadata.repository_url as string | undefined;
  const technologies = projectTechnologies(project);
  const features = wordList(project.metadata.features);

  const toggleArchive = async () => {
    try {
      await update.mutateAsync({
        id: project.id,
        updates: { metadata: { status: archived ? 'active' : 'archived' } },
      });
      toast.success(archived ? 'Back on the list' : 'Archived');
      setEditing(false);
    } catch {
      toast.error("That didn't save. Try again.");
    }
  };

  const handleDelete = async () => {
    try {
      await remove.mutateAsync({ id: project.id, entityType: 'project' });
      toast.success('Deleted');
      setConfirming(false);
      onDeleted();
    } catch {
      toast.error("That didn't delete. Try again.");
    }
  };

  return (
    <article className="flex flex-col gap-1">
      {editing ? (
        <ProjectEdit
          project={project}
          fill={fill}
          archived={archived}
          onDone={() => setEditing(false)}
          onArchive={() => void toggleArchive()}
          onDelete={() => setConfirming(true)}
        />
      ) : (
        <WorkHead
          fill={fill}
          icon={STATUS_ICONS[state.status]}
          iconLabel={projectIconLabel(item)}
          as="h2"
          eyebrow={projectLine(item)}
          title={project.name}
          lead={project.description !== project.name && project.description}
          aside={
            <ProjectHex
              projectId={project.id}
              memories={memories}
              more={Boolean(saved && saved.total > saved.entities.length)}
            />
          }
        >
          {(technologies.length > 0 || features.length > 0) && (
            <dl className="flex flex-wrap gap-x-14 gap-y-4">
              {technologies.length > 0 && (
                <div>
                  <dt className="font-bold">built with</dt>
                  <dd>{technologies.join(', ')}</dd>
                </div>
              )}
              {features.length > 0 && (
                <div>
                  <dt className="font-bold">features</dt>
                  <dd>{features.join(', ')}</dd>
                </div>
              )}
            </dl>
          )}
          <div className="mt-2 flex flex-wrap gap-1">
            <Link href={withProjectsContext('/tasks', project.id)} className={HEAD_ACTION}>
              <HeadIcon icon={FolderKanban} />
              open the board
            </Link>
            {repo && (
              <a href={repo} target="_blank" rel="noopener noreferrer" className={HEAD_ACTION}>
                <HeadIcon icon={ExternalLink} />
                open the repository
              </a>
            )}
            <button
              type="button"
              disabled={!loaded}
              title={
                openError && !loaded ? "It didn't load. Reload the page to edit it." : undefined
              }
              onClick={() => setEditing(true)}
              className={`${HEAD_ACTION} disabled:opacity-60`}
            >
              <HeadIcon icon={EditPencil} />
              edit
            </button>
          </div>
        </WorkHead>
      )}
      <StatusTiles counts={stats.counts} />
      <Tasks projectId={project.id} total={stats.total} />
      <Finished projectId={project.id} />
      <Section title="who's here">
        <ProjectPeople projectId={project.id} />
      </Section>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={`Delete ${project.name}?`}
        description={
          `${stats.total > 0 ? `Its ${countOf(stats.total, 'task')}` : 'Its tasks'}, epics and memories ` +
          "leave the graph with it, and that can't be undone. The notes its memories were saved from " +
          'stay, and agents can still recall those. To keep everything, archive the project instead.'
        }
        confirmLabel="Delete"
        loading={remove.isPending}
        onConfirm={() => void handleDelete()}
      />
    </article>
  );
}
