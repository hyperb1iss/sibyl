'use client';

import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { AddFolderForm, AddSiteForm } from './add-source-form';
import type { NewSource } from './use-source-actions';

interface AddSourceDialogProps {
  /** What is being added, or null when the dialog is closed. */
  kind: 'site' | 'folder' | null;
  onKind: (kind: 'site' | 'folder' | null) => void;
  /** Rejects when the source was not added; the dialog stays open with the reason. */
  onAdd: (source: NewSource) => Promise<void>;
}

export function AddSourceDialog({ kind, onKind, onAdd }: AddSourceDialogProps) {
  const add = async (source: NewSource) => {
    await onAdd(source);
    onKind(null);
  };

  return (
    <Dialog open={kind !== null} onOpenChange={open => !open && onKind(null)}>
      <DialogContent size="lg" aria-describedby={undefined} onOpenAutoFocus={focusFirstField}>
        <DialogHeader>
          <DialogTitle>what should Sibyl read?</DialogTitle>
        </DialogHeader>
        <Tabs
          value={kind ?? 'site'}
          onValueChange={value => onKind(value as 'site' | 'folder')}
          variant="pills"
        >
          <TabsList aria-label="Kind of source">
            <TabsTrigger value="site">a docs site</TabsTrigger>
            <TabsTrigger value="folder">a folder</TabsTrigger>
          </TabsList>
          <TabsContent value="site" className="mt-6">
            <AddSiteForm onAdd={add} />
          </TabsContent>
          <TabsContent value="folder" className="mt-6">
            <AddFolderForm onAdd={add} />
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}

/** The tabs come first in the dialog, but the address is what people came to type. */
function focusFirstField(event: Event) {
  const field = (event.currentTarget as HTMLElement | null)?.querySelector('input');
  if (!field) return;
  event.preventDefault();
  field.focus();
}
