'use client';

import { type KeyboardEvent, useId, useState } from 'react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input, Textarea } from '@/components/ui/input';
import { useCreateEntity } from '@/lib/hooks/graph';

interface CreateProjectDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onCreated?: (projectId: string) => void;
}

function CreateProjectForm({ onClose, onCreated }: Omit<CreateProjectDialogProps, 'isOpen'>) {
  const id = useId();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const createEntity = useCreateEntity();

  const submit = async () => {
    if (!name.trim() || createEntity.isPending) return;
    try {
      const project = await createEntity.mutateAsync({
        name: name.trim(),
        description: description.trim() || undefined,
        entity_type: 'project',
      });
      toast.success(`${project.name} is ready`);
      onClose();
      onCreated?.(project.id);
    } catch {
      toast.error("The project wasn't created. Try again.");
    }
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
      event.preventDefault();
      void submit();
    }
  };

  return (
    <form
      onSubmit={event => {
        event.preventDefault();
        void submit();
      }}
      onKeyDown={onKeyDown}
    >
      <label htmlFor={`${id}-name`} className="mb-1.5 block font-semibold">
        name
      </label>
      <Input
        id={`${id}-name`}
        value={name}
        onChange={event => setName(event.target.value)}
        autoComplete="off"
        className="min-h-16! text-2xl font-bold font-wide"
      />
      <label htmlFor={`${id}-description`} className="mt-5 mb-1.5 block font-semibold">
        what it is, if the name doesn't say
      </label>
      <Textarea
        id={`${id}-description`}
        rows={3}
        value={description}
        onChange={event => setDescription(event.target.value)}
      />
      <DialogFooter>
        <Button type="submit" size="lg" loading={createEntity.isPending} disabled={!name.trim()}>
          create project
        </Button>
        <Button variant="ghost" size="lg" onClick={onClose}>
          cancel
        </Button>
      </DialogFooter>
    </form>
  );
}

export function CreateProjectDialog({ isOpen, ...form }: CreateProjectDialogProps) {
  return (
    <Dialog open={isOpen} onOpenChange={open => !open && form.onClose()}>
      <DialogContent aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>new project</DialogTitle>
        </DialogHeader>
        <CreateProjectForm {...form} />
      </DialogContent>
    </Dialog>
  );
}
