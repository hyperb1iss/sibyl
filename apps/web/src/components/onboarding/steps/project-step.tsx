'use client';

import { useState } from 'react';
import { ENTRY_BUTTON, EntryField, EntryHeading } from '@/components/entry/entry-parts';
import { useCreateEntity } from '@/lib/hooks/graph';
import { StepExits } from './step-exits';

interface ProjectStepProps {
  onBack: () => void;
  onNext: (projectId: string) => void;
  onSkip: () => void;
}

export function ProjectStep({ onBack, onNext, onSkip }: ProjectStepProps) {
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const createEntity = useCreateEntity();

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;

    const project = await createEntity.mutateAsync({
      name: name.trim(),
      description: description.trim() || undefined,
      entity_type: 'project',
    });
    onNext(project.id);
  };

  return (
    <>
      <EntryHeading focus lead="A project keeps its tasks and what you learn about it together.">
        what are you working on?
      </EntryHeading>
      <form onSubmit={handleSubmit} className="flex flex-col gap-6">
        <EntryField
          id="project-name"
          label="project name"
          type="text"
          value={name}
          onChange={event => setName(event.target.value)}
        />
        <EntryField
          id="project-description"
          label="what it's for"
          hint="Optional. Your agents read this too."
          type="text"
          value={description}
          onChange={event => setDescription(event.target.value)}
        />
        <button
          type="submit"
          disabled={!name.trim() || createEntity.isPending}
          className={ENTRY_BUTTON}
        >
          {createEntity.isPending ? 'creating…' : 'create project'}
        </button>
      </form>
      <StepExits onBack={onBack} onSkip={onSkip} />
    </>
  );
}
