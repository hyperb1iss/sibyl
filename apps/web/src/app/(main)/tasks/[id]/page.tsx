'use client';

import { use } from 'react';
import { EntityBreadcrumb } from '@/components/layout/breadcrumb';
import { TaskDetailPanel, TaskDetailSkeleton } from '@/components/tasks';
import { ErrorState } from '@/components/ui/empty-state';
import { failureReason } from '@/lib/api/failure-reason';
import { useProjects, useTask } from '@/lib/hooks';

export default function TaskDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { data: task, isLoading, error } = useTask(id);
  const { data: projectsData } = useProjects();
  const project = projectsData?.entities.find(({ id }) => id === task?.metadata?.project_id);

  if (error) {
    return (
      <>
        <EntityBreadcrumb entityType="task" entityName="Error" />
        <ErrorState title="Couldn't open this task" message={failureReason(error)} />
      </>
    );
  }

  return (
    <>
      <EntityBreadcrumb
        entityType="task"
        entityName={task?.name || 'Loading...'}
        parentProject={project && { id: project.id, name: project.name }}
      />
      {isLoading || !task ? <TaskDetailSkeleton /> : <TaskDetailPanel task={task} />}
    </>
  );
}
