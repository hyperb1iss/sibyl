import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';
import { CaptureMemoryDialog } from './capture-memory-dialog';

const hooks = vi.hoisted(() => ({
  useCreateEntity: vi.fn(),
}));

const toast = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
}));

const scope = vi.hoisted(() => ({ useProjectFilter: vi.fn() }));

vi.mock('@/lib/hooks/graph', () => hooks);
vi.mock('@/lib/hooks/work-items', () => ({
  useProjects: () => ({ data: { entities: [{ id: 'project_1', name: 'Billing' }] } }),
}));
vi.mock('@/lib/project-context', () => scope);
vi.mock('sonner', () => ({ toast }));

describe('CaptureMemoryDialog', () => {
  beforeEach(() => {
    scope.useProjectFilter.mockReturnValue(undefined);
  });

  it('derives a title when only memory content is provided', async () => {
    const mutateAsync = vi.fn().mockResolvedValue({ id: 'entity_123' });
    hooks.useCreateEntity.mockReturnValue({
      mutateAsync,
      isPending: false,
    });

    const onClose = vi.fn();
    const { user } = render(<CaptureMemoryDialog isOpen onClose={onClose} />);

    await user.type(
      screen.getByLabelText('Memory'),
      'Shipped the benchmark entry points and verified the live stack path.'
    );
    await user.click(screen.getByRole('button', { name: 'save memory' }));

    expect(mutateAsync).toHaveBeenCalledWith({
      name: 'Shipped the benchmark entry points and verified the live stack path.',
      content: 'Shipped the benchmark entry points and verified the live stack path.',
      entity_type: 'episode',
      tags: undefined,
      metadata: { capture_mode: 'quick', capture_surface: 'dashboard' },
    });
    expect(onClose).toHaveBeenCalledOnce();
  });

  it('uses the typed title and parsed tags when provided', async () => {
    const mutateAsync = vi.fn().mockResolvedValue({ id: 'entity_456' });
    hooks.useCreateEntity.mockReturnValue({
      mutateAsync,
      isPending: false,
    });

    const { user } = render(<CaptureMemoryDialog isOpen onClose={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: 'pattern' }));
    await user.type(screen.getByLabelText('title'), 'Reliable ingest pattern');
    await user.type(screen.getByLabelText('Memory'), 'Queue first, then link graph.');
    await user.type(screen.getByLabelText('tags'), 'ingest, queue , graph');
    await user.click(screen.getByRole('button', { name: 'save memory' }));

    expect(mutateAsync).toHaveBeenCalledWith({
      name: 'Reliable ingest pattern',
      content: 'Queue first, then link graph.',
      entity_type: 'pattern',
      tags: ['ingest', 'queue', 'graph'],
      metadata: { capture_mode: 'quick', capture_surface: 'dashboard' },
    });
  });

  it('supports capturing a procedure directly', async () => {
    const mutateAsync = vi.fn().mockResolvedValue({ id: 'entity_789' });
    hooks.useCreateEntity.mockReturnValue({
      mutateAsync,
      isPending: false,
    });

    const { user } = render(<CaptureMemoryDialog isOpen onClose={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: 'how-to' }));
    await user.type(screen.getByLabelText('title'), 'Nightly restore drill');
    await user.type(
      screen.getByLabelText('Memory'),
      'Step 1 validate backup. Step 2 restore to scratch. Step 3 compare counts.'
    );
    await user.click(screen.getByRole('button', { name: 'save memory' }));

    expect(mutateAsync).toHaveBeenCalledWith({
      name: 'Nightly restore drill',
      content: 'Step 1 validate backup. Step 2 restore to scratch. Step 3 compare counts.',
      entity_type: 'procedure',
      tags: undefined,
      metadata: { capture_mode: 'quick', capture_surface: 'dashboard' },
    });
  });

  it('files the memory in the project in view, until another is picked', async () => {
    const mutateAsync = vi.fn().mockResolvedValue({ id: 'entity_1' });
    hooks.useCreateEntity.mockReturnValue({ mutateAsync, isPending: false });
    scope.useProjectFilter.mockReturnValue('project_1');

    const { user } = render(<CaptureMemoryDialog isOpen onClose={vi.fn()} />);
    expect(screen.getByRole('combobox', { name: 'project' })).toHaveTextContent('Billing');
    await user.type(screen.getByLabelText('Memory'), 'Invoices close on the first.');
    await user.keyboard('{Meta>}{Enter}{/Meta}');

    expect(mutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({
        metadata: {
          capture_mode: 'quick',
          capture_surface: 'dashboard',
          project_id: 'project_1',
        },
      })
    );
  });

  it('keeps what was typed when the save fails', async () => {
    const onClose = vi.fn();
    hooks.useCreateEntity.mockReturnValue({
      mutateAsync: vi.fn().mockRejectedValue(new Error('offline')),
      isPending: false,
    });

    const { user } = render(<CaptureMemoryDialog isOpen onClose={onClose} />);
    await user.type(screen.getByLabelText('Memory'), 'Keep me.');
    await user.click(screen.getByRole('button', { name: 'save memory' }));

    expect(toast.error).toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByLabelText('Memory')).toHaveValue('Keep me.');
  });
});
