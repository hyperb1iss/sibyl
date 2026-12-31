'use client';

import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { AddFolderForm } from './add-source-form';
import type { NewSource } from './use-source-actions';

interface AddSourceDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Rejects when the source was not added; the dialog stays open with the reason. */
  onAdd: (source: NewSource) => Promise<void>;
}

export function AddSourceDialog({ open, onOpenChange, onAdd }: AddSourceDialogProps) {
  const add = async (source: NewSource) => {
    await onAdd(source);
    onOpenChange(false);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="lg" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>what should Sibyl read?</DialogTitle>
        </DialogHeader>
        <AddFolderForm onAdd={add} />
      </DialogContent>
    </Dialog>
  );
}
