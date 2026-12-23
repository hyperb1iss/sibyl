import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Entity } from '@/lib/api/graph';
import { render, screen } from '@/test/utils';
import { TaskDetailPanel } from './task-detail-panel';

const updateStatus = vi.hoisted(() => vi.fn());

vi.mock('next/navigation', async original => ({
  ...(await original<typeof import('next/navigation')>()),
  useRouter: () => ({ push: vi.fn() }),
}));
vi.mock('@/lib/hooks/work-items', async original => ({
  ...(await original<typeof import('@/lib/hooks/work-items')>()),
  useProjects: () => ({ data: { entities: [{ id: 'proj-a', name: 'Alpha' }] } }),
  useTaskUpdateStatus: () => ({ mutateAsync: updateStatus, isPending: false }),
}));
vi.mock('./task-notes-section', () => ({ TaskNotesSection: () => null }));

function panel(metadata: Record<string, unknown>, extra: Partial<Entity> = {}) {
  const task: Entity = {
    id: 'task-1',
    entity_type: 'task',
    name: 'Ship the fix',
    description: 'Ship the fix',
    content: 'Ship the fix',
    category: null,
    languages: [],
    tags: [],
    metadata: { project_id: 'proj-a', ...metadata },
    source_file: null,
    created_at: null,
    updated_at: null,
    ...extra,
  };
  return render(<TaskDetailPanel task={task} />);
}

describe('TaskDetailPanel', () => {
  beforeEach(() => updateStatus.mockReset().mockResolvedValue(undefined));

  it('opens an archived task, which has no column on the board', () => {
    panel({ status: 'archived' });

    expect(screen.getByRole('heading', { level: 1, name: 'Ship the fix' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Move it, now archived' })).toBeInTheDocument();
  });

  it('says the title once when nobody wrote more than that', () => {
    panel({ status: 'todo' });

    expect(screen.getAllByText('Ship the fix')).toHaveLength(1);
  });

  it('offers the next step and moves the task there', async () => {
    const { user } = panel({ status: 'blocked', blocker_reason: 'the keys' });

    expect(screen.getByText('the keys')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'unblock it' }));

    expect(updateStatus).toHaveBeenCalledExactlyOnceWith({ id: 'task-1', status: 'doing' });
  });

  it('names the epic beside the title and leaves it out of what is connected', () => {
    const link = { relationship: 'RELATED_TO', direction: 'outgoing' as const };
    panel(
      { status: 'doing', epic_id: 'epic-1' },
      {
        related: [
          { id: 'epic-1', name: 'Faster checkout', entity_type: 'epic', ...link },
          { id: 'note-1', name: 'A note on this task', entity_type: 'note', ...link },
          { id: 'task-2', name: 'Warm the cache', entity_type: 'task', ...link },
        ],
      }
    );

    expect(screen.getAllByText('Faster checkout')).toHaveLength(1);
    expect(screen.queryByText('A note on this task')).not.toBeInTheDocument();
    expect(screen.getByText('Warm the cache')).toBeInTheDocument();
  });
});
