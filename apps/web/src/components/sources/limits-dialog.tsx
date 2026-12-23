'use client';

import { type FormEvent, useState } from 'react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { failureReason } from '@/lib/api/failure-reason';
import type { CrawlSource } from '@/lib/api/sources';
import { useUpdateSource } from '@/lib/hooks';
import { CrawlLimitFields } from './crawl-limits';
import { patternLines } from './source-words';

/** Changes how much of a site is read, from the next time it is. */
export function LimitsDialog({
  source,
  open,
  onOpenChange,
}: {
  source: CrawlSource;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="lg" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>what to read</DialogTitle>
        </DialogHeader>
        <LimitsForm source={source} onDone={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}

// Mounted only while the dialog is open, so it always starts from what is saved.
function LimitsForm({ source, onDone }: { source: CrawlSource; onDone: () => void }) {
  const update = useUpdateSource();
  const [limits, setLimits] = useState({
    depth: source.crawl_depth,
    only: source.include_patterns.join('\n'),
    skip: source.exclude_patterns.join('\n'),
  });

  const save = async (event: FormEvent) => {
    event.preventDefault();
    try {
      await update.mutateAsync({
        id: source.id,
        updates: {
          crawl_depth: limits.depth,
          include_patterns: patternLines(limits.only),
          exclude_patterns: patternLines(limits.skip),
        },
      });
      toast.success('Saved for the next read');
      onDone();
    } catch (error) {
      toast.error('That did not save', { description: failureReason(error) });
    }
  };

  return (
    <form onSubmit={save}>
      <div className="flex flex-col gap-6">
        <CrawlLimitFields
          limits={limits}
          onChange={changes => setLimits(previous => ({ ...previous, ...changes }))}
        />
      </div>
      <DialogFooter>
        <Button type="submit" size="lg" loading={update.isPending}>
          save
        </Button>
        <Button size="lg" variant="secondary" onClick={onDone}>
          cancel
        </Button>
      </DialogFooter>
    </form>
  );
}
