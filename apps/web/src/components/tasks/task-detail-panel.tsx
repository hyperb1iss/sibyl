'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useState } from 'react';
import { toast } from 'sonner';
import { RelatedEntitiesSection } from '@/components/entities/related-entities-section';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import {
  Archive,
  ChevronDown,
  EditPencil,
  GitPullRequest,
  STATUS_ICONS,
} from '@/components/ui/icons';
import { Markdown } from '@/components/ui/markdown';
import type { Entity } from '@/lib/api/graph';
import { TASK_NOTES_LIMIT, type TaskStatus } from '@/lib/api/work-items';
import { entityHref } from '@/lib/constants/entities';
import { TASK_STATUSES } from '@/lib/constants/tasks';
import { useDeleteEntity, useUpdateEntity } from '@/lib/hooks/graph';
import { useProjects, useTaskNotes, useTaskUpdateStatus } from '@/lib/hooks/work-items';
import { memoryText } from '@/lib/memory-text';
import { TaskBlocker } from './task-blocker';
import { TaskEdit } from './task-edit';
import { TaskFacts } from './task-facts';
import { TaskLearnings } from './task-learnings';
import { TaskNotesSection } from './task-notes-section';
import { NEXT_STEPS, statusLook } from './task-state';
import { HEAD_ACTION, HeadIcon, WorkHead } from './work-head';

/** One task: its state and the next step set large, then everything said about it. */
export function TaskDetailPanel({ task }: { task: Entity }) {
  const router = useRouter();
  const [editing, setEditing] = useState(false);
  const updateStatus = useTaskUpdateStatus();
  const updateEntity = useUpdateEntity();
  const deleteEntity = useDeleteEntity();
  const { data: projectsData } = useProjects();
  const { data: notes } = useTaskNotes(task.id);

  const text = (key: string) => {
    const value = task.metadata[key];
    return typeof value === 'string' && value ? value : undefined;
  };
  const status = (text('status') ?? 'todo') as TaskStatus;
  const { label, fill } = statusLook(status);
  const projectId = text('project_id');
  const projects = projectsData?.entities ?? [];
  const project = projects.find(({ id }) => id === projectId);
  const epicId = text('epic_id');
  const epic = task.related?.find(({ id }) => id === epicId);
  // The project, the epic and the notes have their own places on the page.
  const related = (task.related ?? []).filter(
    ({ id, entity_type }) => id !== projectId && id !== epicId && entity_type !== 'note'
  );
  const pullRequest = text('pr_url');
  const learnings = text('learnings');
  const { lead, body } = memoryText(task);

  const save = async (field: string, value: unknown) => {
    try {
      await updateEntity.mutateAsync({
        id: task.id,
        updates: { metadata: { [field]: value } },
      });
      toast.success('Saved');
    } catch (error) {
      toast.error("That didn't save. Try again.");
      throw error;
    }
  };

  const moveTo = async (next: TaskStatus) => {
    if (next === status) return;
    try {
      await updateStatus.mutateAsync({ id: task.id, status: next });
      toast.success(`Now ${statusLook(next).label}`);
    } catch {
      toast.error(`It's still ${label}. Try again.`);
    }
  };

  const handleDelete = async () => {
    try {
      await deleteEntity.mutateAsync({ id: task.id, entityType: 'task' });
      toast.success('Deleted');
      router.push('/tasks');
    } catch {
      toast.error("That didn't delete. Try again.");
    }
  };

  return (
    <article className="flex flex-col gap-1">
      {editing ? (
        <TaskEdit task={task} fill={fill} onDone={() => setEditing(false)} />
      ) : (
        <WorkHead
          fill={fill}
          icon={status === 'archived' ? Archive : STATUS_ICONS[status]}
          eyebrow={
            <>
              {label}
              {project && (
                <>
                  {' in '}
                  <Link href={entityHref(project.id, 'project')} className="hover:underline">
                    {project.name}
                  </Link>
                </>
              )}
              {epic && (
                <>
                  {', part of '}
                  <Link href={entityHref(epic.id, 'epic')} className="hover:underline">
                    {epic.name}
                  </Link>
                </>
              )}
            </>
          }
          title={task.name}
          lead={lead !== task.name && lead}
        >
          {status === 'blocked' && (
            <TaskBlocker
              reason={text('blocker_reason')}
              onSave={reason => save('blocker_reason', reason || null)}
            />
          )}
          <div className="mt-2 flex flex-wrap gap-1">
            {(NEXT_STEPS[status] ?? []).map(step => (
              <button
                key={step.to}
                type="button"
                disabled={updateStatus.isPending}
                onClick={() => void moveTo(step.to)}
                className={HEAD_ACTION}
              >
                <HeadIcon icon={STATUS_ICONS[step.to]} />
                {step.label}
              </button>
            ))}
            {pullRequest && (
              <a
                href={pullRequest}
                target="_blank"
                rel="noopener noreferrer"
                className={HEAD_ACTION}
              >
                <HeadIcon icon={GitPullRequest} />
                open the pull request
              </a>
            )}
            <DropdownMenu>
              <DropdownMenuTrigger
                disabled={updateStatus.isPending}
                aria-label={`Move it, now ${label}`}
                className={HEAD_ACTION}
              >
                move it
                <HeadIcon icon={ChevronDown} />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start">
                <DropdownMenuRadioGroup
                  value={status}
                  onValueChange={next => void moveTo(next as TaskStatus)}
                >
                  {TASK_STATUSES.map(option => (
                    <DropdownMenuRadioItem key={option} value={option}>
                      {statusLook(option).label}
                    </DropdownMenuRadioItem>
                  ))}
                </DropdownMenuRadioGroup>
              </DropdownMenuContent>
            </DropdownMenu>
            <button type="button" onClick={() => setEditing(true)} className={HEAD_ACTION}>
              <HeadIcon icon={EditPencil} />
              edit
            </button>
          </div>
        </WorkHead>
      )}

      <div className="flex flex-col items-stretch gap-1 lg:flex-row lg:items-start">
        <div className="flex min-w-0 flex-col gap-1 lg:flex-[2.2_1_0]">
          {body && body !== task.name && !editing && (
            <div className="bg-sc-bg-elevated px-[clamp(1.375rem,3vw,2.75rem)] py-8 text-lg">
              <Markdown content={body} className="max-w-[42em]" />
            </div>
          )}
          {(status === 'done' || learnings) && (
            <TaskLearnings
              learnings={learnings}
              onSave={value => save('learnings', value || null)}
            />
          )}
          <TaskNotesSection taskId={task.id} />
          {related.length > 0 && (
            <div className="pt-9">
              <RelatedEntitiesSection
                entityId={task.id}
                entityName={task.name}
                entityType="task"
                related={related}
              />
            </div>
          )}
        </div>
        <div className="min-w-0 lg:sticky lg:top-header lg:flex-[1_1_0]">
          <TaskFacts
            task={task}
            projects={projects}
            noteCount={notes && notes.count < TASK_NOTES_LIMIT ? notes.count : undefined}
            isDeleting={deleteEntity.isPending}
            onSave={save}
            onDelete={() => void handleDelete()}
          />
        </div>
      </div>
    </article>
  );
}
