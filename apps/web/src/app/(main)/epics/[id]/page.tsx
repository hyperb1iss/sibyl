'use client';

import Link from 'next/link';
import { use } from 'react';
import { RelatedEntitiesSection } from '@/components/entities/related-entities-section';
import { EpicDetailSkeleton } from '@/components/epics';
import { countsFromTasks, EPIC_LOOK, progressWords } from '@/components/epics/epic-state';
import { EntityBreadcrumb } from '@/components/layout/breadcrumb';
import { StatusTiles } from '@/components/tasks/status-bar';
import { TaskGroups } from '@/components/tasks/task-rows';
import { HEAD_ACTION, HeadIcon, WorkHead } from '@/components/tasks/work-head';
import { ErrorState } from '@/components/ui/empty-state';
import { FolderKanban, Network, STATUS_ICONS } from '@/components/ui/icons';
import { Markdown } from '@/components/ui/markdown';
import { failureReason } from '@/lib/api/failure-reason';
import { withProjectsContext } from '@/lib/constants/navigation';
import { useEpic, useEpicTasks, useProjects } from '@/lib/hooks';
import { memoryText } from '@/lib/memory-text';

export default function EpicDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { data: epic, isLoading, error } = useEpic(id);
  const { data: tasksData, isLoading: tasksLoading, error: tasksError } = useEpicTasks(id);
  const { data: projectsData } = useProjects();

  if (error) {
    return (
      <>
        <EntityBreadcrumb entityType="epic" entityName="Error" />
        <ErrorState title="Couldn't open this epic" message={failureReason(error)} />
      </>
    );
  }
  if (isLoading || tasksLoading || !epic) return <EpicDetailSkeleton />;

  const tasks = tasksData?.entities ?? [];
  const { counts, total, status } = countsFromTasks(
    epic.metadata?.status as string | undefined,
    tasks
  );
  const { label, fill, status: look } = EPIC_LOOK[status];
  const { lead, body } = memoryText(epic);
  const priority = epic.metadata?.priority;
  const projectId = epic.metadata?.project_id as string | undefined;
  const project = projectsData?.entities.find(({ id: known }) => known === projectId);
  const shown = new Set([projectId, ...tasks.map(task => task.id)]);
  const related = (epic.related ?? []).filter(item => !shown.has(item.id));

  return (
    <div>
      <EntityBreadcrumb
        entityType="epic"
        entityName={epic.name}
        parentProject={project && { id: project.id, name: project.name }}
      />
      <div className="flex flex-col gap-1">
        <WorkHead
          fill={fill}
          icon={STATUS_ICONS[look]}
          eyebrow={
            <>
              {label} epic
              {project && (
                <>
                  {' in '}
                  <Link href={`/projects/${project.id}`} className="hover:underline">
                    {project.name}
                  </Link>
                </>
              )}
              {(priority === 'critical' || priority === 'high') && `, ${priority} priority`}
            </>
          }
          title={epic.name}
          lead={lead !== epic.name && lead}
          aside={
            total > 0 && (
              <p className="shrink-0 text-center">
                <span className="block text-[clamp(4rem,9vw,8rem)] leading-none font-extrabold font-widest">
                  {Math.round((counts.done / total) * 100)}%
                </span>
                <span className="text-lg font-semibold">{progressWords({ counts, total })}</span>
              </p>
            )
          }
        >
          <div className="mt-2 flex flex-wrap gap-1">
            {project && (
              <Link href={withProjectsContext('/tasks', project.id)} className={HEAD_ACTION}>
                <HeadIcon icon={FolderKanban} />
                open the board
              </Link>
            )}
            <Link href={`/graph?selected=${epic.id}`} className={HEAD_ACTION}>
              <HeadIcon icon={Network} />
              see it in the graph
            </Link>
          </div>
        </WorkHead>
        <StatusTiles counts={counts} />
        {body && (
          <div className="bg-sc-bg-elevated px-[clamp(1.375rem,3vw,2.75rem)] py-8 text-lg">
            <Markdown content={body} className="max-w-[42em]" />
          </div>
        )}
        {tasksError && !tasksData && (
          <ErrorState title="Couldn't load its tasks" message={failureReason(tasksError)} />
        )}
        {tasksData && total === 0 && (
          <div className="bg-sc-bg-elevated px-6.5 py-10">
            <h2 className="text-title">no tasks in it yet.</h2>
            <p className="mt-2 max-w-[34em] text-lg text-sc-fg-muted">
              Ask an agent to break this epic down, or pick it under "more" when you make a task.
              They line up here in the order they need you.
            </p>
          </div>
        )}
      </div>
      <TaskGroups tasks={tasks} withDone />
      {related.length > 0 && (
        <div className="pt-9">
          <RelatedEntitiesSection
            entityId={epic.id}
            entityName={epic.name}
            entityType="epic"
            related={related}
            graphLink={false}
          />
        </div>
      )}
    </div>
  );
}
