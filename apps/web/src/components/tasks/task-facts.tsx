'use client';

import Link from 'next/link';
import { type ReactNode, useState } from 'react';
import { toast } from 'sonner';
import { EditableDate, EditableSelect, EditableTags, EditableText } from '@/components/editable';
import { countOf } from '@/components/home/home-format';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import type { Entity } from '@/lib/api/graph';
import { formatDateTime } from '@/lib/constants/formatting';
import { withProjectsContext } from '@/lib/constants/navigation';
import { TASK_PRIORITIES, TASK_PRIORITY_CONFIG } from '@/lib/constants/tasks';
import { NamedAvatar } from './named-avatar';

const TAG_IDEAS = [
  'frontend',
  'backend',
  'database',
  'devops',
  'testing',
  'docs',
  'security',
  'performance',
  'feature',
  'bug',
  'refactor',
  'chore',
  'research',
];
const TECHNOLOGY_IDEAS = ['React', 'TypeScript', 'Python', 'Next.js', 'GraphQL', 'Tailwind'];
const PRIORITY_OPTIONS = TASK_PRIORITIES.map(value => ({ value, label: value }));

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="mb-1 font-bold">{label}</dt>
      <dd className="text-lg break-words">{children}</dd>
    </div>
  );
}

function whatDeletingTakes(notes: number | undefined): string {
  if (notes === 0) return "This can't be undone.";
  const theNotes = notes ? `The ${countOf(notes, 'note')}` : 'The notes';
  return `${theNotes} on it ${notes === 1 ? 'goes' : 'go'} too, and that can't be undone.`;
}

/** The few facts people look for, and the rest behind "details". */
export function TaskFacts({
  task,
  projects,
  noteCount,
  isDeleting,
  onSave,
  onDelete,
}: {
  task: Entity;
  projects: { id: string; name: string }[];
  /** Left out while nobody knows how many there are. */
  noteCount?: number;
  isDeleting: boolean;
  /** Saves one field; null clears it. Rejects when it didn't save. */
  onSave: (field: string, value: unknown) => Promise<void>;
  onDelete: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const text = (key: string) => {
    const value = task.metadata[key];
    return typeof value === 'string' ? value : '';
  };
  const words = (key: string) => {
    const value = task.metadata[key];
    return Array.isArray(value) ? (value as string[]) : [];
  };
  const hours = (key: string) => String(task.metadata[key] ?? '');
  const saveHours = (key: string) => async (value: string) => {
    if (value && !Number.isFinite(Number(value))) {
      toast.error('Hours need a number, like 2.5.');
      throw new Error('not a number');
    }
    await onSave(key, value ? Number(value) : null);
  };

  const projectId = text('project_id');
  const priority = text('priority') || 'medium';
  const branch = text('branch_name');
  const pullRequest = text('pr_url');

  const branchField = (
    <EditableText
      label="Branch"
      value={branch}
      onSave={value => onSave('branch_name', value || null)}
      placeholder="add a branch"
      className="font-mono text-base"
    />
  );

  return (
    <aside aria-label="About this task" className="bg-sc-bg-elevated px-6.5 py-6">
      <dl className="flex flex-col gap-5">
        <Fact label="who has it">
          <EditableTags
            values={words('assignees')}
            onSave={value => onSave('assignees', value)}
            addLabel="add someone"
            mark={name => <NamedAvatar name={name} className="self-center!" />}
          />
        </Fact>
        <Fact label="due">
          <EditableDate
            label="Due"
            value={text('due_date') || undefined}
            onSave={value => onSave('due_date', value ?? null)}
          />
        </Fact>
        <Fact label="priority">
          <EditableSelect
            label="Priority"
            value={priority}
            options={PRIORITY_OPTIONS}
            onSave={value => onSave('priority', value)}
            renderValue={option => (
              <span
                className={
                  option?.value === 'critical'
                    ? `font-bold ${TASK_PRIORITY_CONFIG.critical.textClass}`
                    : option?.value === 'high'
                      ? 'font-bold'
                      : ''
                }
              >
                {option?.label ?? priority}
              </span>
            )}
          />
        </Fact>
        <Fact label="project">
          <EditableSelect
            label="Project"
            value={projectId}
            options={[
              { value: '', label: 'no project' },
              ...projects.map(({ id, name }) => ({ value: id, label: name })),
            ]}
            onSave={value => onSave('project_id', value || null)}
          />
          {projectId && (
            <Link
              href={withProjectsContext('/tasks', projectId)}
              className="mt-1 block text-base text-sc-fg-muted underline underline-offset-4 hover:text-sc-fg-primary"
            >
              everything on its board
            </Link>
          )}
        </Fact>
        {branch && <Fact label="branch">{branchField}</Fact>}
      </dl>

      <details className="group mt-6">
        <summary className="flex min-h-11 cursor-pointer list-none items-center text-lg font-semibold underline underline-offset-4 [&::-webkit-details-marker]:hidden">
          <span className="group-open:hidden">details</span>
          <span className="hidden group-open:inline">fewer details</span>
        </summary>
        <dl className="mt-3 flex flex-col gap-5">
          {!branch && <Fact label="branch">{branchField}</Fact>}
          <Fact label="pull request">
            <EditableText
              label="Pull request"
              value={pullRequest}
              onSave={value => onSave('pr_url', value || null)}
              placeholder="add the link"
              className="break-all"
            />
          </Fact>
          <Fact label="feature">
            <EditableText
              label="Feature"
              value={text('feature')}
              onSave={value => onSave('feature', value || null)}
              placeholder="add a feature"
            />
          </Fact>
          <Fact label="tags">
            <EditableTags
              values={words('tags')}
              onSave={value => onSave('tags', value)}
              addLabel="add a tag"
              suggestions={TAG_IDEAS}
            />
          </Fact>
          <Fact label="technologies">
            <EditableTags
              values={words('technologies')}
              onSave={value => onSave('technologies', value)}
              addLabel="add a technology"
              suggestions={TECHNOLOGY_IDEAS}
            />
          </Fact>
          <Fact label="hours expected">
            <EditableText
              label="Hours expected"
              value={hours('estimated_hours')}
              onSave={saveHours('estimated_hours')}
              placeholder="add a guess"
            />
          </Fact>
          <Fact label="hours it took">
            <EditableText
              label="Hours it took"
              value={hours('actual_hours')}
              onSave={saveHours('actual_hours')}
              placeholder="add the hours"
            />
          </Fact>
          {task.created_at && <Fact label="made">{formatDateTime(task.created_at)}</Fact>}
          {task.updated_at && task.updated_at !== task.created_at && (
            <Fact label="last changed">{formatDateTime(task.updated_at)}</Fact>
          )}
          <Fact label="id">
            <code className="font-mono text-base break-all">{task.id}</code>
          </Fact>
        </dl>
        <button
          type="button"
          onClick={() => setConfirming(true)}
          className="mt-6 min-h-11 bg-sc-bg-highlight px-4.5 font-semibold font-wide text-sc-red transition-colors duration-100 hover:bg-fill-red hover:text-fill-ink"
        >
          delete this task
        </button>
      </details>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Delete this task?"
        description={whatDeletingTakes(noteCount)}
        confirmLabel="Delete"
        loading={isDeleting}
        onConfirm={onDelete}
      />
    </aside>
  );
}
