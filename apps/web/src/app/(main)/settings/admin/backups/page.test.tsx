import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useBackupSettings: vi.fn(),
  useBackups: vi.fn(),
  useCreateBackup: vi.fn(),
  useDeleteBackup: vi.fn(),
  useUpdateBackupSettings: vi.fn(),
}));

vi.mock('@/lib/hooks', () => hooks);

import BackupsPage from './page';

describe('BackupsPage', () => {
  let createBackupMutateAsync: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    createBackupMutateAsync = vi.fn().mockResolvedValue({});
    hooks.useBackupSettings.mockReturnValue({
      data: {
        enabled: true,
        schedule: '0 2 * * *',
        retention_days: 30,
        include_database_dump: true,
        include_graph: true,
        database_dump_supported: false,
        archive_contents: ['auth.json', 'content.json', 'graph.json', 'metadata.json'],
        last_backup_at: '2026-04-14T16:00:00Z',
        last_backup_id: 'backup_123',
      },
      isLoading: false,
    });
    hooks.useBackups.mockReturnValue({
      data: {
        total: 2,
        backups: [
          {
            id: 'row_1',
            backup_id: 'backup_123',
            status: 'completed',
            filename: 'backup_123.tar.gz',
            size_bytes: 1024,
            entity_count: 42,
            relationship_count: 21,
            duration_seconds: 12,
            triggered_by: 'manual',
            created_at: '2026-04-14T16:00:00Z',
            started_at: '2026-04-14T16:00:00Z',
            completed_at: '2026-04-14T16:00:12Z',
            error: null,
          },
          {
            id: 'row_2',
            backup_id: 'backup_124',
            status: 'in_progress',
            filename: null,
            size_bytes: 0,
            entity_count: 0,
            relationship_count: 0,
            duration_seconds: 0,
            triggered_by: 'scheduled',
            created_at: '2026-04-14T17:00:00Z',
            started_at: '2026-04-14T17:00:01Z',
            completed_at: null,
            error: null,
          },
        ],
      },
      isLoading: false,
      refetch: vi.fn(),
    });
    hooks.useUpdateBackupSettings.mockReturnValue({
      mutateAsync: vi.fn().mockResolvedValue({}),
      isPending: false,
    });
    hooks.useCreateBackup.mockReturnValue({
      mutateAsync: createBackupMutateAsync,
      isPending: false,
    });
    hooks.useDeleteBackup.mockReturnValue({
      mutateAsync: vi.fn().mockResolvedValue({}),
      isPending: false,
    });
  });

  it('leads with the state of the newest backup and lists them newest first', () => {
    render(<BackupsPage />);

    expect(screen.getByRole('heading', { level: 1, name: 'backing up now.' })).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: 'back up automatically' })).toBeChecked();
    expect(screen.getByText('still running')).toBeInTheDocument();
    expect(screen.getByText(/42 memories and tasks, 1 KB, made by hand/)).toBeInTheDocument();
    // One that is still running has nothing to download or delete.
    expect(screen.getAllByRole('button', { name: /^download the backup/ })).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: /^delete the backup/ })).toHaveLength(1);
  });

  it.each([
    ['5 2 * * *', 'Every day at 02:05, server time. The server keeps each one for 45 days.'],
    [
      '15 4 * * 3',
      'On the schedule 15 4 * * 3, server time. The server keeps each one for 45 days.',
    ],
    [
      '0 */6 * * *',
      'On the schedule 0 */6 * * *, server time. The server keeps each one for 45 days.',
    ],
  ])('states the server schedule %s and offers no way to change it', (schedule, words) => {
    hooks.useBackupSettings.mockReturnValue({
      data: { enabled: true, schedule, retention_days: 45, last_backup_at: null },
      isLoading: false,
    });
    render(<BackupsPage />);

    expect(screen.getByText(words)).toBeInTheDocument();
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  });

  it('never claims automatic backups on a server that schedules none', () => {
    hooks.useBackupSettings.mockReturnValue({
      data: { enabled: true, schedule: null, retention_days: 30, last_backup_at: null },
      isLoading: false,
    });
    hooks.useBackups.mockReturnValue({ data: { total: 0, backups: [] }, isLoading: false });
    render(<BackupsPage />);

    const automatic = screen.getByRole('switch', { name: 'back up automatically' });
    expect(automatic).not.toBeChecked();
    expect(automatic).toBeDisabled();
    expect(screen.getByText('This server runs no scheduled backups.')).toBeInTheDocument();
    expect(screen.queryByText(/when the schedule comes round/)).not.toBeInTheDocument();
  });

  it('turns automatic backups off without touching the server schedule', async () => {
    const mutateAsync = vi.fn().mockResolvedValue({});
    hooks.useUpdateBackupSettings.mockReturnValue({ mutateAsync, isPending: false });
    const { user } = render(<BackupsPage />);

    await user.click(screen.getByRole('switch', { name: 'back up automatically' }));

    expect(mutateAsync).toHaveBeenCalledWith({ enabled: false });
  });

  it('deletes a backup only after asking', async () => {
    const mutateAsync = vi.fn().mockResolvedValue({});
    hooks.useDeleteBackup.mockReturnValue({ mutateAsync, isPending: false });
    const { user } = render(<BackupsPage />);

    await user.click(screen.getByRole('button', { name: /^delete the backup/ }));
    expect(mutateAsync).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'delete backup' }));
    expect(mutateAsync).toHaveBeenCalledWith('backup_123');
  });

  it('creates full organization backups without include switches', async () => {
    const { user } = render(<BackupsPage />);

    await user.click(screen.getByRole('button', { name: 'back up now' }));

    expect(createBackupMutateAsync).toHaveBeenCalledTimes(1);
    expect(createBackupMutateAsync).toHaveBeenCalledWith({});
  });
});
