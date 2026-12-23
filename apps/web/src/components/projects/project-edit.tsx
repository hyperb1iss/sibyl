'use client';

import { useId, useState } from 'react';
import { toast } from 'sonner';
import { HEAD_ACTION, HEAD_FIELD, WorkHeadForm } from '@/components/tasks/work-head';
import type { TaskSummary } from '@/lib/api/work-items';
import { useUpdateEntity } from '@/lib/hooks';

export function wordList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter(word => typeof word === 'string') : [];
}

/** What a project is built with; older records keep it under `tech_stack`. */
export function projectTechnologies(project: TaskSummary): string[] {
  return wordList(project.metadata.technologies ?? project.metadata.tech_stack);
}

function splitWords(text: string): string[] {
  return [
    ...new Set(
      text
        .split(',')
        .map(word => word.trim())
        .filter(Boolean)
    ),
  ];
}

/** Everything about a project you can change, in place of its head. */
export function ProjectEdit({
  project,
  fill,
  archived,
  onDone,
  onArchive,
  onDelete,
}: {
  project: TaskSummary;
  fill: string;
  archived: boolean;
  onDone: () => void;
  onArchive: () => void;
  onDelete: () => void;
}) {
  const id = useId();
  const update = useUpdateEntity();
  // Changes are measured from here, not from what a teammate has saved since.
  const [before] = useState({
    name: project.name,
    description: project.description === project.name ? '' : (project.description ?? ''),
    repo: (project.metadata.repository_url as string | undefined) ?? '',
    technologies: projectTechnologies(project).join(', '),
    features: wordList(project.metadata.features).join(', '),
  });
  const [draft, setDraft] = useState(before);
  const field = (key: keyof typeof before) => ({
    id: `${id}-${key}`,
    value: draft[key],
    onChange: (event: { target: { value: string } }) =>
      setDraft({ ...draft, [key]: event.target.value }),
    className: HEAD_FIELD,
  });

  const save = async () => {
    const changed = (key: keyof typeof before) => draft[key].trim() !== before[key];
    const metadata = {
      // null is what clears a field; leaving it out keeps the old value.
      ...(changed('repo') && { repository_url: draft.repo.trim() || null }),
      ...(changed('technologies') && { technologies: splitWords(draft.technologies) }),
      ...(changed('features') && { features: splitWords(draft.features) }),
    };
    const updates = {
      ...(changed('name') && draft.name.trim() && { name: draft.name.trim() }),
      // Without a description of its own a project holds its name there.
      ...((changed('description') || (changed('name') && !before.description)) && {
        description: draft.description.trim(),
      }),
      ...(Object.keys(metadata).length > 0 && { metadata }),
    };
    if (Object.keys(updates).length > 0) {
      try {
        await update.mutateAsync({ id: project.id, updates });
        toast.success('Saved');
      } catch {
        toast.error("That didn't save. Try again.");
        return;
      }
    }
    onDone();
  };

  return (
    <WorkHeadForm fill={fill} onSubmit={() => void save()}>
      <label className="font-bold" htmlFor={`${id}-name`}>
        name
        <input
          {...field('name')}
          required
          className={`${HEAD_FIELD} text-2xl! font-bold! font-wide`}
        />
      </label>
      <label className="font-bold" htmlFor={`${id}-description`}>
        what it is
        <textarea {...field('description')} rows={3} />
      </label>
      <label className="font-bold" htmlFor={`${id}-repo`}>
        repository link
        <input {...field('repo')} type="url" placeholder="https://" />
      </label>
      <div className="flex flex-wrap gap-5">
        <label className="flex-[1_1_16rem] font-bold" htmlFor={`${id}-technologies`}>
          built with, commas between
          <input {...field('technologies')} />
        </label>
        <label className="flex-[1_1_16rem] font-bold" htmlFor={`${id}-features`}>
          features, commas between
          <input {...field('features')} />
        </label>
      </div>
      <div className="flex flex-wrap gap-1">
        <button type="submit" disabled={update.isPending} className={HEAD_ACTION}>
          {update.isPending ? 'saving…' : 'save'}
        </button>
        <button type="button" onClick={onDone} className={HEAD_ACTION}>
          cancel
        </button>
        <span className="flex flex-wrap gap-1 sm:ml-auto">
          <button type="button" onClick={onArchive} className={HEAD_ACTION}>
            {archived ? 'bring it back' : 'archive it'}
          </button>
          <button type="button" onClick={onDelete} className={HEAD_ACTION}>
            delete it
          </button>
        </span>
      </div>
    </WorkHeadForm>
  );
}
