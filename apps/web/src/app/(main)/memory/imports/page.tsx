'use client';

import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { toast } from 'sonner';
import { useSetBreadcrumb } from '@/components/layout/breadcrumb';
import { FormPageSkeleton } from '@/components/memory/form-page-skeleton';
import { ImportForm } from '@/components/memory/import-form';
import { SourceImportProgress } from '@/components/memory/source-import-progress';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
import {
  useCancelSourceImport,
  useMemorySourceImport,
  useResumeSourceImport,
} from '@/lib/hooks/memory';

const LINK =
  'inline-flex min-h-11 items-center text-lg text-sc-fg-muted underline underline-offset-4 hover:text-sc-fg-primary';

function RunningImport({ importId }: { importId: string }) {
  const query = useMemorySourceImport(importId);
  const resumeImport = useResumeSourceImport();
  const cancelImport = useCancelSourceImport();

  const resume = async () => {
    try {
      // Left out, the size of a batch and who may read it stay as they were agreed.
      await resumeImport.mutateAsync({ importId });
    } catch {
      toast.error("Couldn't carry on. Try again.");
    }
  };

  const cancel = async () => {
    try {
      await cancelImport.mutateAsync(importId);
    } catch {
      toast.error("Couldn't call it off. Try again.");
    }
  };

  if (query.isLoading) return <FormPageSkeleton heading="one moment." />;
  if (query.error || !query.data) {
    return (
      <ErrorState
        title="this import isn't here"
        message="It may be gone, or it may be someone else's."
        action={
          <Link href="/memory/imports" className={LINK}>
            bring something in
          </Link>
        }
      />
    );
  }

  const { status } = query.data;
  const over = status === 'completed' || status === 'failed' || status === 'canceled';
  return (
    <SourceImportProgress
      status={query.data}
      actions={
        <>
          {(!over || status === 'failed') && (
            <div className="flex flex-wrap gap-1">
              {(status === 'paused' || status === 'failed') && (
                <Button loading={resumeImport.isPending} onClick={() => void resume()}>
                  carry on
                </Button>
              )}
              {!over && (
                <>
                  <Button
                    variant="secondary"
                    loading={query.isFetching}
                    onClick={() => void query.refetch()}
                  >
                    check again
                  </Button>
                  <Button
                    variant="danger"
                    loading={cancelImport.isPending}
                    onClick={() => void cancel()}
                  >
                    call it off
                  </Button>
                </>
              )}
            </div>
          )}
          <Link href="/memory/captures" className={LINK}>
            see the notes
          </Link>
          <Link href="/memory/imports" className={LINK}>
            bring in something else
          </Link>
        </>
      }
    />
  );
}

export default function MemoryImportsPage() {
  const router = useRouter();
  const importId = useSearchParams().get('id')?.trim() ?? '';

  useSetBreadcrumb([
    { label: 'Home', href: '/' },
    { label: 'Memory', href: '/memory' },
    { label: 'Import' },
  ]);

  if (importId) return <RunningImport key={importId} importId={importId} />;
  return (
    <ImportForm
      onStarted={({ import_id }) =>
        router.replace(`/memory/imports?id=${encodeURIComponent(import_id)}`, { scroll: false })
      }
    />
  );
}
