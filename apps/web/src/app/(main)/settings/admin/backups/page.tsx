'use client';

import { useState } from 'react';
import { toast } from 'sonner';
import {
  SettingsEmpty,
  SettingsPageHeader,
  SettingsPageSkeleton,
  SettingsProblem,
  SettingsRow,
  SettingsSection,
} from '@/components/settings/primitives';
import { Button } from '@/components/ui/button';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { Switch } from '@/components/ui/switch';
import type { BackupInfo } from '@/lib/api';
import { api } from '@/lib/api';
import { failureReason } from '@/lib/api/failure-reason';
import { formatActivityTime } from '@/lib/constants/activity';
import { formatDateTime } from '@/lib/constants/formatting';
import {
  useBackupSettings,
  useBackups,
  useCreateBackup,
  useDeleteBackup,
  useUpdateBackupSettings,
} from '@/lib/hooks';
import { useNow } from '@/lib/hooks/now';

/** When the server backs up. A schedule that is not once a day stays in cron's own words. */
function describeSchedule(cron: string): string {
  const daily = /^(\d{1,2}) (\d{1,2}) \* \* \*$/.exec(cron);
  if (!daily) return `On the schedule ${cron}, server time.`;
  const [, minute, hour] = daily;
  return `Every day at ${hour.padStart(2, '0')}:${minute.padStart(2, '0')}, server time.`;
}

function formatBytes(bytes: number): string {
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const step = bytes > 0 ? Math.min(units.length - 1, Math.floor(Math.log2(bytes) / 10)) : 0;
  return `${Number((bytes / 1024 ** step).toFixed(1)).toLocaleString('en-US')} ${units[step]}`;
}

const inProgress = (backup: BackupInfo | undefined) =>
  backup?.status === 'pending' || backup?.status === 'in_progress';

/** The one thing worth knowing about backups: how long ago the last good one was. */
function headline(latest: BackupInfo | undefined, lastGoodAt: string | null, now: number): string {
  if (inProgress(latest)) return 'backing up now.';
  if (latest?.status === 'failed') return 'the last backup failed.';
  return lastGoodAt ? `backed up ${formatActivityTime(lastGoodAt, now)}.` : 'no backups yet.';
}

function BackupHint({ backup }: { backup: BackupInfo }) {
  const by = backup.triggered_by === 'scheduled' ? 'automatic' : 'made by hand';
  if (inProgress(backup)) {
    return <span className="font-semibold text-sc-yellow">still running</span>;
  }
  if (backup.status === 'failed') {
    return (
      <>
        <span className="font-semibold text-sc-red">failed</span>, {by}
        {backup.error && <span className="block text-sc-red">{backup.error}</span>}
      </>
    );
  }
  return (
    <>
      {backup.entity_count.toLocaleString('en-US')} memories and tasks,{' '}
      {formatBytes(backup.size_bytes)}, {by}
    </>
  );
}

export default function BackupsPage() {
  const settings = useBackupSettings();
  const list = useBackups();
  const updateSettings = useUpdateBackupSettings();
  const createBackup = useCreateBackup();
  const deleteBackup = useDeleteBackup();
  const [deleting, setDeleting] = useState<BackupInfo | null>(null);
  const now = useNow();

  if (settings.isLoading || list.isLoading) return <SettingsPageSkeleton rows={3} />;

  const backups = [...(list.data?.backups ?? [])].sort((a, b) =>
    b.created_at.localeCompare(a.created_at)
  );
  const lastGood = backups.find(backup => backup.status === 'completed');
  const lastGoodAt =
    lastGood?.completed_at ?? lastGood?.created_at ?? settings.data?.last_backup_at ?? null;
  const schedule = settings.data?.schedule ?? null;
  const automatic = schedule !== null && settings.data?.enabled === true;

  const create = async () => {
    try {
      await createBackup.mutateAsync({});
      toast.success('Backup started');
      list.refetch();
    } catch (error) {
      toast.error(failureReason(error, "Couldn't start a backup."));
    }
  };

  const setAutomatic = async (enabled: boolean) => {
    try {
      await updateSettings.mutateAsync({ enabled });
    } catch (error) {
      toast.error(failureReason(error, "Couldn't save that."));
    }
  };

  const remove = async () => {
    if (!deleting) return;
    try {
      await deleteBackup.mutateAsync(deleting.backup_id);
      toast.success('Backup deleted');
    } catch (error) {
      toast.error(failureReason(error, "Couldn't delete the backup."));
    } finally {
      setDeleting(null);
    }
  };

  return (
    <>
      <SettingsPageHeader
        title={list.error ? 'backups' : headline(backups[0], lastGoodAt, now)}
        actions={
          <Button onClick={create} loading={createBackup.isPending}>
            back up now
          </Button>
        }
      />

      {settings.data && (
        <SettingsRow
          label="back up automatically"
          hint={
            schedule === null
              ? 'This server runs no scheduled backups.'
              : `${describeSchedule(schedule)} The server keeps each one for ${settings.data.retention_days} days.`
          }
        >
          <Switch
            size="lg"
            checked={automatic}
            onCheckedChange={setAutomatic}
            disabled={schedule === null || updateSettings.isPending}
            aria-label="back up automatically"
          />
        </SettingsRow>
      )}

      <SettingsSection
        title="your backups"
        lead="Each one holds this organization's memories, tasks and members, without passwords or API keys. Keep downloads somewhere safe."
        actions={
          <Button
            variant="secondary"
            onClick={() => list.refetch()}
            aria-label="refresh the list of backups"
          >
            refresh
          </Button>
        }
      >
        {list.error ? (
          <SettingsProblem
            action={
              <Button variant="secondary" onClick={() => list.refetch()}>
                try again
              </Button>
            }
          >
            Your backups didn't load.
          </SettingsProblem>
        ) : backups.length === 0 ? (
          <SettingsEmpty>
            {automatic
              ? 'Nothing here yet. The first one lands when the schedule comes round.'
              : 'Nothing here yet. Back up now to make the first one.'}
          </SettingsEmpty>
        ) : (
          backups.map(backup => {
            const date = formatDateTime(backup.created_at);
            return (
              <SettingsRow key={backup.id} label={date} hint={<BackupHint backup={backup} />}>
                {backup.status === 'completed' && backup.filename && (
                  <Button
                    variant="secondary"
                    onClick={() => window.open(api.backups.download(backup.backup_id), '_blank')}
                    aria-label={`download the backup from ${date}`}
                  >
                    download
                  </Button>
                )}
                {backup.status !== 'in_progress' && (
                  <Button
                    variant="danger"
                    onClick={() => setDeleting(backup)}
                    disabled={deleteBackup.isPending}
                    aria-label={`delete the backup from ${date}`}
                  >
                    delete
                  </Button>
                )}
              </SettingsRow>
            );
          })
        )}
      </SettingsSection>

      <ConfirmDialog
        open={!!deleting}
        onOpenChange={open => !open && setDeleting(null)}
        title="delete this backup?"
        description={
          deleting &&
          `The backup from ${formatDateTime(deleting.created_at)} goes for good. You can't undo it.`
        }
        confirmLabel="delete backup"
        cancelLabel="cancel"
        loading={deleteBackup.isPending}
        onConfirm={remove}
      />
    </>
  );
}
