'use client';

import { useState } from 'react';
import { EditableTags, EditableText } from '@/components/editable';
import { RelatedEntitiesSection } from '@/components/entities/related-entities-section';
import { CheckCircle2, Hash, Pencil } from '@/components/ui/icons';
import { Markdown } from '@/components/ui/markdown';
import type { Entity } from '@/lib/api/graph';
import type { TaskStatusType } from '@/lib/constants/tasks';
import { TaskNotesSection } from './task-notes-section';

interface TaskContentSectionsProps {
  task: Entity;
  status: TaskStatusType;
  technologies: string[];
  tags: string[];
  learnings: string | undefined;
  onUpdateField: (field: string, value: unknown, metadataField?: boolean) => Promise<void>;
}

/**
 * Main content area: Details, Technologies, Tags, Learnings, Related Knowledge.
 */
export function TaskContentSections({
  task,
  status,
  technologies,
  tags,
  learnings,
  onUpdateField,
}: TaskContentSectionsProps) {
  const [editingContent, setEditingContent] = useState(false);
  const [editingLearnings, setEditingLearnings] = useState(false);

  return (
    <div className="lg:col-span-2 space-y-6">
      {/* Details */}
      <div className="bg-sc-bg-base rounded-xl p-6">
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-sm font-semibold text-sc-fg-subtle">Details</h2>
          <button
            type="button"
            onClick={() => setEditingContent(!editingContent)}
            className={`p-1.5 rounded-lg transition-all ${
              editingContent
                ? 'bg-fill-magenta text-fill-ink'
                : 'text-sc-fg-subtle hover:text-sc-fg-muted hover:bg-sc-bg-surface'
            }`}
            title={editingContent ? 'View markdown' : 'Edit'}
          >
            <Pencil width={14} height={14} />
          </button>
        </div>
        {editingContent ? (
          <EditableText
            value={task.content || ''}
            onSave={async v => {
              await onUpdateField('content', v || undefined, false);
              setEditingContent(false);
            }}
            placeholder="Add detailed content, requirements, notes... (Markdown supported)"
            multiline
            rows={10}
          />
        ) : task.content ? (
          <Markdown content={task.content} />
        ) : (
          <button
            type="button"
            onClick={() => setEditingContent(true)}
            className="text-sc-fg-subtle italic hover:text-sc-fg-muted transition-colors"
          >
            Add detailed content, requirements, notes...
          </button>
        )}
      </div>

      {/* Technologies */}
      <div className="bg-sc-bg-base rounded-xl p-6">
        <h2 className="text-sm font-semibold text-sc-fg-subtle mb-4">Technologies</h2>
        <EditableTags
          values={technologies}
          onSave={v => onUpdateField('technologies', v.length > 0 ? v : undefined)}
          tagClassName="bg-fill-cyan text-fill-ink"
          placeholder="Add technology"
          suggestions={['React', 'TypeScript', 'Python', 'Next.js', 'GraphQL', 'Tailwind']}
        />
      </div>

      {/* Tags */}
      <div className="bg-sc-bg-elevated rounded-xl p-6">
        <h2 className="text-sm font-semibold text-sc-violet mb-4 flex items-center gap-2">
          <Hash width={16} height={16} />
          Tags
        </h2>
        <EditableTags
          values={tags}
          onSave={v => onUpdateField('tags', v.length > 0 ? v : undefined)}
          tagClassName="bg-fill-magenta text-fill-ink"
          placeholder="Add tag"
          addPlaceholder="Type tag and press Enter"
          suggestions={[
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
          ]}
        />
        {tags.length === 0 && (
          <p className="text-xs text-sc-fg-subtle mt-3 italic">
            Tags are auto-generated when creating tasks. Add more to help organize and filter.
          </p>
        )}
      </div>

      {/* Notes */}
      <TaskNotesSection taskId={task.id} />

      {/* Learnings - show when done or has content */}
      {(status === 'done' || learnings) && (
        <div className="bg-sc-bg-elevated rounded-xl p-6">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-sm font-semibold text-sc-green flex items-center gap-2">
              <CheckCircle2 width={16} height={16} />
              Learnings
            </h2>
            <button
              type="button"
              onClick={() => setEditingLearnings(!editingLearnings)}
              className={`p-1.5 rounded-lg transition-all ${
                editingLearnings
                  ? 'bg-fill-green text-fill-ink'
                  : 'text-sc-fg-subtle hover:text-sc-fg-muted hover:bg-sc-bg-surface'
              }`}
              title={editingLearnings ? 'View markdown' : 'Edit'}
            >
              <Pencil width={14} height={14} />
            </button>
          </div>
          {editingLearnings ? (
            <EditableText
              value={learnings || ''}
              onSave={async v => {
                await onUpdateField('learnings', v || undefined);
                setEditingLearnings(false);
              }}
              placeholder="What did you learn? Capture insights... (Markdown supported)"
              multiline
              rows={6}
            />
          ) : learnings ? (
            <Markdown content={learnings} />
          ) : (
            <button
              type="button"
              onClick={() => setEditingLearnings(true)}
              className="text-sc-fg-subtle italic hover:text-sc-fg-muted transition-colors"
            >
              What did you learn? Capture insights...
            </button>
          )}
        </div>
      )}

      {/* Related Entities */}
      {task.related && task.related.length > 0 && (
        <div className="bg-sc-bg-base rounded-xl p-6">
          <RelatedEntitiesSection
            entityId={task.id}
            entityName={task.name}
            entityType="task"
            related={task.related}
            title="Linked Knowledge"
          />
        </div>
      )}
    </div>
  );
}
