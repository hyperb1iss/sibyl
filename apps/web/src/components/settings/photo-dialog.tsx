'use client';

import { type DragEvent, useRef, useState } from 'react';
import { toast } from 'sonner';
import { SettingsField } from '@/components/settings/primitives';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';

const MAX_BYTES = 5 * 1024 * 1024;

function PhotoForm({
  currentUrl,
  isSaving,
  onSave,
  onClose,
}: {
  currentUrl: string | null;
  isSaving: boolean;
  onSave: (url: string) => void;
  onClose: () => void;
}) {
  // An uploaded photo is a data URL, far too long to show in the link field.
  const [link, setLink] = useState(currentUrl?.startsWith('data:') ? '' : (currentUrl ?? ''));
  const [upload, setUpload] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [broken, setBroken] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const url = upload ?? link.trim();

  const readFile = (file: File | undefined) => {
    if (!file) return;
    if (!file.type.startsWith('image/')) {
      toast.error('That file is not an image');
      return;
    }
    if (file.size > MAX_BYTES) {
      toast.error('Photos can be up to 5 MB');
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      setBroken(false);
      setUpload(reader.result as string);
    };
    reader.readAsDataURL(file);
  };

  const drop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    readFile(event.dataTransfer.files[0]);
  };

  return (
    <form
      onSubmit={event => {
        event.preventDefault();
        if (url) onSave(url);
      }}
    >
      <div
        role="group"
        aria-label="Photo file"
        onDragOver={event => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={drop}
        className={`flex min-h-44 flex-wrap items-center gap-x-6 gap-y-4 p-6 transition-colors duration-100 ${
          dragging ? 'bg-fill-magenta text-fill-ink' : 'bg-sc-bg-highlight'
        }`}
      >
        {url && !broken && (
          <img
            src={url}
            alt="How it will look"
            onError={() => setBroken(true)}
            className="hex w-28 object-cover"
          />
        )}
        <div>
          <Button
            variant="secondary"
            className="bg-sc-bg-surface"
            onClick={() => fileInput.current?.click()}
          >
            choose a file
          </Button>
          <p className="mt-2">or drop one here, up to 5 MB</p>
        </div>
        <input
          ref={fileInput}
          type="file"
          accept="image/*"
          aria-label="Photo file"
          onChange={event => readFile(event.target.files?.[0])}
          className="hidden"
        />
      </div>
      <div className="mt-6">
        <SettingsField label="or paste a link to one" htmlFor="photo-link">
          <Input
            id="photo-link"
            type="url"
            value={link}
            onChange={event => {
              setLink(event.target.value);
              setUpload(null);
              setBroken(false);
            }}
            placeholder="https://example.com/me.jpg"
          />
        </SettingsField>
      </div>
      <DialogFooter>
        <Button type="submit" disabled={!url} loading={isSaving}>
          save photo
        </Button>
        <Button variant="ghost" onClick={onClose}>
          cancel
        </Button>
      </DialogFooter>
    </form>
  );
}

export function PhotoDialog({
  open,
  onClose,
  ...form
}: {
  open: boolean;
  onClose: () => void;
  currentUrl: string | null;
  isSaving: boolean;
  onSave: (url: string) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={next => !next && onClose()}>
      <DialogContent aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>your photo</DialogTitle>
        </DialogHeader>
        <PhotoForm {...form} onClose={onClose} />
      </DialogContent>
    </Dialog>
  );
}
