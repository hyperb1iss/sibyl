'use client';

import { useState } from 'react';
import { ENTRY_BUTTON, EntryField, EntryHeading } from '@/components/entry/entry-parts';
import { useCreateEntity } from '@/lib/hooks/graph';
import { StepExits } from './step-exits';

interface TaskStepProps {
  projectId: string | null;
  onBack: () => void;
  onNext: () => void;
  onSkip: () => void;
}

export function TaskStep({ projectId, onBack, onNext, onSkip }: TaskStepProps) {
  const [title, setTitle] = useState('');
  const createEntity = useCreateEntity();

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return;

    await createEntity.mutateAsync({
      name: title.trim(),
      entity_type: 'task',
      metadata: {
        priority: 'medium',
        status: 'todo',
        ...(projectId && { project_id: projectId }),
      },
    });
    onNext();
  };

  return (
    <>
      <EntryHeading
        focus
        lead="Give it one thing to start with. Your agents can pick it up from here."
      >
        what's first?
      </EntryHeading>
      <form onSubmit={handleSubmit}>
        <EntryField
          id="task-title"
          label="task"
          type="text"
          value={title}
          onChange={event => setTitle(event.target.value)}
        />
        <button
          type="submit"
          disabled={!title.trim() || createEntity.isPending}
          className={`${ENTRY_BUTTON} mt-6`}
        >
          {createEntity.isPending ? 'creating…' : 'create task'}
        </button>
      </form>
      <StepExits onBack={onBack} onSkip={onSkip} />
    </>
  );
}
