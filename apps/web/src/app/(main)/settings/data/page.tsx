'use client';

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { type ChangeEvent, useRef, useState } from 'react';
import { toast } from 'sonner';
import { SettingsPageHeader, SettingsProblem, SettingsRow } from '@/components/settings/primitives';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { api, type BackupData } from '@/lib/api';
import { failureReason } from '@/lib/api/failure-reason';

const count = (value: number) => value.toLocaleString('en-US');

function contents(entities: number, relationships: number): string {
  return `${count(entities)} memories and tasks, and ${count(relationships)} links between them`;
}

function saveFile(data: BackupData) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `sibyl-backup-${new Date().toISOString().split('T')[0]}.json`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

export default function DataSettingsPage() {
  const queryClient = useQueryClient();
  const fileInput = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<{ name: string; data: BackupData } | null>(null);
  const [skipExisting, setSkipExisting] = useState(true);

  const backup = useMutation({
    mutationFn: () => api.admin.backup(),
    onSuccess: result => {
      if (result.success && result.backup_data) saveFile(result.backup_data);
    },
  });

  const restore = useMutation({
    mutationFn: (data: BackupData) => api.admin.restore(data, skipExisting),
    onSuccess: () => {
      queryClient.invalidateQueries();
      setFile(null);
    },
  });

  const readFile = (event: ChangeEvent<HTMLInputElement>) => {
    const picked = event.target.files?.[0];
    // Clearing the input lets the same file be picked again.
    event.target.value = '';
    if (!picked) return;
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const data = JSON.parse(reader.result as string) as BackupData;
        const { version, entities, relationships, entity_count, relationship_count } = data;
        if (!version || !entities || !relationships) throw new Error();
        if (!Number.isInteger(entity_count + relationship_count)) throw new Error();
        restore.reset();
        setFile({ name: picked.name, data });
      } catch {
        toast.error("That file isn't a Sibyl copy");
      }
    };
    reader.readAsText(picked);
  };

  const deleted = (restore.data?.integrity_conflicts ?? []).filter(
    ({ reason }) => reason === 'retained_tombstone'
  ).length;
  const skipped = (restore.data?.entities_skipped ?? 0) - deleted;
  const failures = restore.data?.errors ?? [];

  return (
    <>
      <SettingsPageHeader title="your data" />
      <div className="flex flex-col gap-1">
        <SettingsRow
          label="download a copy"
          hint={
            backup.data?.success ? (
              <span className="font-semibold text-sc-green">
                Downloaded {contents(backup.data.entity_count, backup.data.relationship_count)}.
              </span>
            ) : (
              'Every memory, task and project in this organization, in one file.'
            )
          }
        >
          <Button
            variant="secondary"
            onClick={() => backup.mutate()}
            loading={backup.isPending}
            aria-label="download a copy"
          >
            download
          </Button>
        </SettingsRow>
        {(backup.isError || backup.data?.success === false) && (
          <SettingsProblem>
            The copy failed. {backup.error?.message ?? backup.data?.message}
          </SettingsProblem>
        )}

        <input
          ref={fileInput}
          type="file"
          accept=".json"
          aria-label="Copy to restore"
          onChange={readFile}
          className="hidden"
        />
        <SettingsRow
          label="restore from a copy"
          hint={
            restore.data ? (
              <span className={`font-semibold ${restore.data.success ? 'text-sc-green' : ''}`}>
                Restored{' '}
                {contents(restore.data.entities_restored, restore.data.relationships_restored)}.
                {skipped > 0 && ` ${count(skipped)} were already here.`}
                {deleted > 0 && (
                  <span className="text-sc-yellow">
                    {` ${count(deleted)} stayed out, because they were deleted here since.`}
                  </span>
                )}
              </span>
            ) : (
              "Adds what's in the file to the organization you're in now."
            )
          }
        >
          <Button variant="secondary" onClick={() => fileInput.current?.click()}>
            {file ? 'choose another file' : 'choose a file'}
          </Button>
        </SettingsRow>

        {file && (
          <div className="bg-sc-bg-elevated px-5.5 py-6">
            <p className="text-2xl font-bold font-wide wrap-anywhere">{file.name}</p>
            <p className="mt-1 text-lg text-sc-fg-muted">
              {contents(file.data.entity_count, file.data.relationship_count)}
            </p>
            <div className="my-6">
              <Checkbox
                checked={skipExisting}
                onCheckedChange={checked => setSkipExisting(checked === true)}
                label="leave what's already here alone"
              />
              {!skipExisting && (
                <p className="mt-3 font-semibold text-sc-yellow">
                  Anything in both places is replaced by the version in the file, unless it was
                  moved or hidden here since.
                </p>
              )}
            </div>
            <div className="flex flex-wrap gap-1">
              <Button
                variant={skipExisting ? 'primary' : 'danger'}
                onClick={() => restore.mutate(file.data)}
                loading={restore.isPending}
              >
                {skipExisting ? 'restore' : 'restore and replace'}
              </Button>
              <Button variant="ghost" onClick={() => setFile(null)}>
                cancel
              </Button>
            </div>
          </div>
        )}
        {restore.isError && (
          <SettingsProblem>The restore failed. {failureReason(restore.error)}</SettingsProblem>
        )}
        {failures.length > 0 && (
          <SettingsProblem>The restore didn't finish. {failures.join(' ')}</SettingsProblem>
        )}
      </div>
    </>
  );
}
