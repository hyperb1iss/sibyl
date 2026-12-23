'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input, Textarea } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { getEntityFill, getEntityLabel } from '@/lib/constants/entities';
import { useCreateEntity } from '@/lib/hooks/graph';
import { useProjects } from '@/lib/hooks/work-items';
import { useProjectFilter } from '@/lib/project-context';

const CAPTURE_TITLE_CHARS = 72;
// Radix Select has no empty value.
const NO_PROJECT = 'none';

const KINDS = ['episode', 'decision', 'pattern', 'procedure', 'error_pattern'] as const;
type Kind = (typeof KINDS)[number];

function deriveCaptureTitle(content: string) {
  const compact = content.replace(/\s+/g, ' ').trim();
  if (compact.length <= CAPTURE_TITLE_CHARS) return compact;
  return `${compact.slice(0, CAPTURE_TITLE_CHARS - 1).replace(/[ ,;:-]+$/, '')}…`;
}

interface CaptureMemoryDialogProps {
  isOpen: boolean;
  onClose: () => void;
  captureSurface?: string;
}

/** Save a memory: what to remember first, then how to file it. */
export function CaptureMemoryDialog({
  isOpen,
  onClose,
  captureSurface = 'dashboard',
}: CaptureMemoryDialogProps) {
  const createEntity = useCreateEntity();
  const { data: projects } = useProjects({ enabled: isOpen });
  const projectInView = useProjectFilter();
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [tags, setTags] = useState('');
  const [kind, setKind] = useState<Kind>('episode');
  // Undefined until someone picks: then the project in view stands in.
  const [pickedProject, setPickedProject] = useState<string>();
  const project = pickedProject ?? projectInView ?? NO_PROJECT;

  useEffect(() => {
    if (!isOpen) return;
    setTitle('');
    setContent('');
    setTags('');
    setKind('episode');
    setPickedProject(undefined);
  }, [isOpen]);

  const derivedTitle = useMemo(() => deriveCaptureTitle(content), [content]);

  const handleSubmit = useCallback(
    async (event?: React.FormEvent) => {
      event?.preventDefault();
      if (!content.trim() || createEntity.isPending) return;

      try {
        await createEntity.mutateAsync({
          name: title.trim() || derivedTitle,
          content: content.trim(),
          entity_type: kind,
          tags: tags
            ? tags
                .split(',')
                .map(tag => tag.trim())
                .filter(Boolean)
            : undefined,
          metadata: {
            capture_mode: 'quick',
            capture_surface: captureSurface,
            ...(project !== NO_PROJECT && { project_id: project }),
          },
        });
        toast.success('Saved');
        onClose();
      } catch {
        toast.error("That didn't save. Try again.");
      }
    },
    [captureSurface, content, createEntity, derivedTitle, kind, onClose, project, tags, title]
  );

  const handleKeyDown = useCallback(
    (event: React.KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
        event.preventDefault();
        void handleSubmit();
      }
    },
    [handleSubmit]
  );

  return (
    <Dialog open={isOpen} onOpenChange={open => !open && onClose()}>
      <DialogContent size="lg" onKeyDown={handleKeyDown}>
        <DialogHeader>
          <DialogTitle className="sm:text-3xl">save a memory</DialogTitle>
          <DialogDescription className="sr-only">
            Everyone on your team and their agents can find it later.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="flex flex-col gap-6">
          <Textarea
            value={content}
            onChange={event => setContent(event.target.value)}
            rows={6}
            aria-label="Memory"
            placeholder="What should everyone know next time?"
            className="px-5! py-4! text-2xl leading-snug font-medium"
          />

          <fieldset>
            <legend className="mb-2 font-semibold">kind</legend>
            <div className="flex flex-wrap gap-1">
              {KINDS.map(option => (
                <button
                  key={option}
                  type="button"
                  aria-pressed={option === kind}
                  onClick={() => setKind(option)}
                  className={`min-h-11 px-4.5 font-semibold font-wide transition-colors duration-100 ${
                    option === kind
                      ? getEntityFill(option)
                      : 'bg-sc-bg-highlight text-sc-fg-muted hover:bg-sc-bg-surface hover:text-sc-fg-primary'
                  }`}
                >
                  {getEntityLabel(option)}
                </button>
              ))}
            </div>
          </fieldset>

          <div className="grid gap-6 sm:grid-cols-2">
            <div>
              <label htmlFor="capture-project" className="mb-2 block font-semibold">
                project
              </label>
              <Select value={project} onValueChange={setPickedProject}>
                <SelectTrigger id="capture-project">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={NO_PROJECT}>none</SelectItem>
                  {(projects?.entities ?? []).map(({ id, name }) => (
                    <SelectItem key={id} value={id}>
                      {name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div>
              <label htmlFor="capture-tags" className="mb-2 block font-semibold">
                tags
              </label>
              <Input
                id="capture-tags"
                value={tags}
                onChange={event => setTags(event.target.value)}
                placeholder="billing, retries"
              />
            </div>
            <div className="sm:col-span-2">
              <label htmlFor="capture-title" className="mb-2 block font-semibold">
                title
              </label>
              <Input
                id="capture-title"
                value={title}
                onChange={event => setTitle(event.target.value)}
                placeholder={derivedTitle || 'your first words, unless you write one'}
                className="text-ellipsis"
              />
            </div>
          </div>

          <div className="mt-2 flex gap-1">
            <Button
              type="submit"
              size="lg"
              loading={createEntity.isPending}
              disabled={!content.trim()}
            >
              save memory
            </Button>
            <Button variant="ghost" size="lg" onClick={onClose}>
              cancel
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
