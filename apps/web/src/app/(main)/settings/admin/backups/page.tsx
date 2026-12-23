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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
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

interface Choice {
  value: string;
  label: string;
}

const SCHEDULES: Choice[] = [
  { value: '0 2 * * *', label: 'every day at 2 AM' },
  { value: '0 6 * * *', label: 'every day at 6 AM' },
  { value: '0 0 * * *', label: 'every day at midnight' },
  { value: '0 */12 * * *', label: 'every 12 hours' },
  { value: '0 */6 * * *', label: 'every 6 hours' },
  { value: '0 2 * * 0', label: 'Sundays at 2 AM' },
  { value: '0 2 * * 1', label: 'Mondays at 2 AM' },
];

const KEEP_FOR: Choice[] = [7, 14, 30, 60, 90, 180, 365].map(days => ({
  value: String(days),
  label: days === 365 ? 'a year' : `${days} days`,
}));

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

function ChoiceSelect({
  label,
  value,
  choices,
  fallback = String,
  disabled,
  onChange,
}: {
  label: string;
  value: string;
  choices: Choice[];
  /** Words for a value that is not one of the choices, when it was set through the API. */
  fallback?: (value: string) => string;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const all = choices.some(choice => choice.value === value)
    ? choices
    : [{ value, label: fallback(value) }, ...choices];
  return (
    <Select value={value} onValueChange={onChange} disabled={disabled}>
      <SelectTrigger className="w-60!" aria-label={label}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {all.map(choice => (
          <SelectItem key={choice.value} value={choice.value}>
            {choice.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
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

  if (settings.isLoading || list.isLoading) return <SettingsPageSkeleton rows={5} />;

  const backups = [...(list.data?.backups ?? [])].sort((a, b) =>
    b.created_at.localeCompare(a.created_at)
  );
  const lastGood = backups.find(backup => backup.status === 'completed');
  const lastGoodAt =
    lastGood?.completed_at ?? lastGood?.created_at ?? settings.data?.last_backup_at ?? null;

  const create = async () => {
    try {
      await createBackup.mutateAsync({});
      toast.success('Backup started');
      list.refetch();
    } catch (error) {
      toast.error(failureReason(error, "Couldn't start a backup."));
    }
  };

  const change = async (updates: Parameters<typeof updateSettings.mutateAsync>[0]) => {
    try {
      await updateSettings.mutateAsync(updates);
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
        <div className="flex flex-col gap-1">
          <SettingsRow label="back up automatically">
            <Switch
              size="lg"
              checked={settings.data.enabled}
              onCheckedChange={enabled => change({ enabled })}
              disabled={updateSettings.isPending}
              aria-label="back up automatically"
            />
          </SettingsRow>
          <SettingsRow label="when">
            <ChoiceSelect
              label="Backup schedule"
              value={settings.data.schedule}
              choices={SCHEDULES}
              disabled={updateSettings.isPending}
              onChange={schedule => change({ schedule })}
            />
          </SettingsRow>
          <SettingsRow label="keep each one for">
            <ChoiceSelect
              label="Backup retention"
              value={String(settings.data.retention_days)}
              choices={KEEP_FOR}
              fallback={days => `${days} days`}
              disabled={updateSettings.isPending}
              onChange={days => change({ retention_days: Number(days) })}
            />
          </SettingsRow>
        </div>
      )}

      <SettingsSection
        title="your backups"
        lead="Each one holds everything in this organization, accounts and API keys included. Keep downloads somewhere safe."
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
            {settings.data?.enabled
              ? 'Nothing here yet. The first one lands when the schedule comes round.'
              : 'Nothing here yet. Back up now, or turn on automatic backups.'}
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
