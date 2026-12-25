'use client';

import { useId, useState } from 'react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog';
import { Input, Label, Textarea } from '@/components/ui/input';
import type { MemoryCorrectionResponse } from '@/lib/api/memory';
import { useApplyMemoryCorrection, usePreviewMemoryCorrection } from '@/lib/hooks/memory';
import {
  CORRECTIONS,
  type CorrectionChoice,
  noteIdFrom,
  previewSentences,
  whatStaysHidden,
} from './correction-actions';

interface SourceCorrectionDialogProps {
  sourceId: string;
  /** An earlier correction took the note away, so it can be brought back. */
  corrected?: boolean;
  /** Its writer has a copy of the words under captures, which this does not reach. */
  copied?: boolean;
  /** What to call the note, which is not its title once its words are hidden. */
  label: string;
  /** What the button that opens this says. */
  trigger?: string;
  onApplied?: () => void;
  className?: string;
}

/** Fixing, hiding or removing a raw note: pick what, see what it changes, then do it. */
export function SourceCorrectionDialog({
  sourceId,
  corrected = false,
  copied = false,
  label,
  trigger = 'correct or hide it',
  onApplied,
  className = '',
}: SourceCorrectionDialogProps) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [choice, setChoice] = useState<CorrectionChoice | null>(null);
  const [reason, setReason] = useState('');
  const [other, setOther] = useState('');
  const [preview, setPreview] = useState<MemoryCorrectionResponse | null>(null);

  const previewCorrection = usePreviewMemoryCorrection();
  const applyCorrection = useApplyMemoryCorrection();
  const choices = CORRECTIONS.filter(({ action }) => action !== 'restore' || corrected);
  const missingOther = Boolean(choice?.other) && !noteIdFrom(other);

  const requestFor = ({ action, other: needs }: CorrectionChoice) => ({
    action,
    reason: reason.trim() || null,
    replacement_source_id: needs?.field === 'replacement_source_id' ? noteIdFrom(other) : null,
    duplicate_of_source_id: needs?.field === 'duplicate_of_source_id' ? noteIdFrom(other) : null,
    metadata: { surface: 'web_memory_source_inspect' },
  });

  const start = (next: boolean) => {
    setOpen(next);
    if (next) {
      setChoice(null);
      setReason('');
      setOther('');
      setPreview(null);
    }
  };

  const handlePreview = async () => {
    if (!choice) return;
    try {
      setPreview(await previewCorrection.mutateAsync({ sourceId, request: requestFor(choice) }));
    } catch {
      toast.error("Couldn't work out what that changes. Try again.");
    }
  };

  const handleApply = async () => {
    if (!choice || !preview?.allowed) return;
    try {
      const result = await applyCorrection.mutateAsync({ sourceId, request: requestFor(choice) });
      if (!result.applied) {
        setPreview({ ...result, allowed: false });
        return;
      }
      if (result.recall_impact.partially_applied) {
        toast.warning(`${choice.done}, but things made from it may still turn up in search`);
      } else if (whatStaysHidden(result)) {
        // It has a command to copy, so it stays until somebody closes it.
        toast.warning(`${choice.done}. ${whatStaysHidden(result)}`, {
          duration: Number.POSITIVE_INFINITY,
          closeButton: true,
        });
      } else {
        toast.success(choice.done);
      }
      setOpen(false);
      onApplied?.();
    } catch {
      toast.error("That didn't save. Try again.");
    }
  };

  return (
    <Dialog open={open} onOpenChange={start}>
      <DialogTrigger className={className}>{trigger}</DialogTrigger>
      <DialogContent size="lg">
        <DialogHeader>
          <DialogTitle>what should change?</DialogTitle>
          <DialogDescription className="line-clamp-2">{label}</DialogDescription>
        </DialogHeader>

        <div className="flex flex-col gap-6">
          <fieldset>
            <legend className="sr-only">What should change</legend>
            <div className="grid gap-1 sm:grid-cols-2">
              {choices.map(option => {
                const checked = option.action === choice?.action;
                return (
                  <label
                    key={option.action}
                    className={`flex min-h-13 cursor-pointer items-center px-4.5 text-lg font-semibold transition-colors duration-100 has-focus-visible:outline-3 has-focus-visible:outline-sc-cyan ${
                      checked
                        ? 'bg-fill-magenta text-fill-ink'
                        : 'bg-sc-bg-highlight hover:bg-sc-bg-surface'
                    }`}
                  >
                    <input
                      type="radio"
                      name={`${id}-action`}
                      value={option.action}
                      checked={checked}
                      onChange={() => {
                        setChoice(option);
                        setPreview(null);
                      }}
                      className="sr-only"
                    />
                    {option.label}
                  </label>
                );
              })}
            </div>
          </fieldset>

          {choice?.other && (
            <div>
              <Label htmlFor={`${id}-other`}>{choice.other.label}</Label>
              <Input
                id={`${id}-other`}
                value={other}
                onChange={event => {
                  setOther(event.target.value);
                  setPreview(null);
                }}
                placeholder="paste its link or ID"
              />
            </div>
          )}

          {choice && (
            <div>
              <Label htmlFor={`${id}-reason`}>why? (optional)</Label>
              <Textarea
                id={`${id}-reason`}
                value={reason}
                onChange={event => {
                  setReason(event.target.value);
                  setPreview(null);
                }}
                rows={2}
                placeholder="so the next person knows"
              />
            </div>
          )}

          {preview && (
            <div
              role="status"
              className={`px-5.5 py-4.5 text-lg font-semibold text-fill-ink ${
                preview.allowed && preview.reversible ? 'bg-fill-yellow' : 'bg-fill-red'
              }`}
            >
              {previewSentences(preview, copied).map(sentence => (
                <p key={sentence}>{sentence}</p>
              ))}
            </div>
          )}
        </div>

        <DialogFooter>
          {preview?.allowed && choice ? (
            <Button
              variant={preview.reversible ? 'primary' : 'danger'}
              loading={applyCorrection.isPending}
              onClick={handleApply}
            >
              {choice.verb}
            </Button>
          ) : (
            <Button
              disabled={!choice || missingOther}
              loading={previewCorrection.isPending}
              onClick={handlePreview}
            >
              see what changes
            </Button>
          )}
          <DialogClose asChild>
            <Button variant="secondary">cancel</Button>
          </DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
