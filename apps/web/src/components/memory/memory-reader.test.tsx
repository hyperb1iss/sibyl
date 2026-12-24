import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useDeleteEntity: vi.fn(),
  useEntities: vi.fn(),
  useEntity: vi.fn(),
  useProjects: vi.fn(),
  useUpdateEntity: vi.fn(),
}));
vi.mock('next/navigation', () => ({
  usePathname: () => '/memory',
  useSearchParams: () => new URLSearchParams(),
}));
const corrections = vi.hoisted(() => ({ preview: vi.fn(), apply: vi.fn() }));
vi.mock('@/lib/hooks', () => hooks);
vi.mock('@/lib/hooks/memory', () => ({
  usePreviewMemoryCorrection: () => ({ mutateAsync: corrections.preview, isPending: false }),
  useApplyMemoryCorrection: () => ({ mutateAsync: corrections.apply, isPending: false }),
}));
vi.mock('@/lib/hooks/activity', () => ({ useTeamActivity: () => ({ data: undefined }) }));
vi.mock('@/lib/project-context', () => ({ useProjectFilters: () => undefined }));
vi.mock('@/components/layout/capture-memory-context', () => ({
  useCaptureMemory: () => ({ openCaptureMemory: vi.fn() }),
}));

import { MemoryReader } from './memory-reader';

const whole = `Hold the lock. ${'It matters. '.repeat(100)}THE END`;
const row = { id: 'm1', entity_type: 'decision', name: 'Locks', metadata: {} };
const listed = { ...row, content: '', description: whole.slice(0, 500) };

describe('MemoryReader', () => {
  const save = vi.fn();

  beforeEach(() => {
    save.mockReset();
    hooks.useDeleteEntity.mockReturnValue({ mutateAsync: vi.fn() });
    hooks.useUpdateEntity.mockReturnValue({ mutateAsync: save });
    hooks.useProjects.mockReturnValue({ data: undefined });
    hooks.useEntities.mockReturnValue({ data: { entities: [listed], total: 1 } });
  });

  it('waits for the whole memory before it can be fixed', async () => {
    hooks.useEntity.mockReturnValue({ data: undefined });
    const { user, rerender } = render(<MemoryReader />);
    expect(screen.getByRole('button', { name: 'fix this memory' })).toBeDisabled();

    hooks.useEntity.mockReturnValue({ data: { ...row, content: whole, description: '' } });
    rerender(<MemoryReader />);
    await user.click(screen.getByRole('button', { name: 'fix this memory' }));
    expect(screen.getByLabelText('title')).toHaveFocus();
    await user.type(screen.getByLabelText('title'), ' first');
    await user.click(screen.getByRole('button', { name: 'save' }));

    expect(save).toHaveBeenCalledWith({
      id: 'm1',
      updates: { name: 'Locks first' },
    });
  });

  it('deletes a memory at the note it was saved from, which agents recall too', async () => {
    hooks.useEntity.mockReturnValue({
      data: { ...row, content: whole, description: '', metadata: { raw_memory_id: 'raw-1' } },
    });
    corrections.preview.mockResolvedValue({
      allowed: true,
      action: 'delete',
      reversible: true,
      recall_impact: {},
      affected_derived_ids: [],
    });
    corrections.apply.mockResolvedValue({ applied: true, recall_impact: {} });
    const { user } = render(<MemoryReader />);
    await user.click(screen.getByRole('button', { name: 'fix this memory' }));
    expect(screen.queryByRole('button', { name: 'delete this memory' })).toBeNull();
    expect(screen.getByText(/still recall the words it was saved with/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'delete or hide it' }));
    await user.click(screen.getByRole('radio', { name: 'delete it' }));
    await user.click(screen.getByRole('button', { name: 'see what changes' }));
    expect(
      await screen.findByText('Whoever saved it may still have a private copy in captures.')
    ).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'delete it' }));

    expect(corrections.apply).toHaveBeenCalledExactlyOnceWith({
      sourceId: 'raw-1',
      request: expect.objectContaining({ action: 'delete' }),
    });
    expect(save).not.toHaveBeenCalled();
  });

  it('deletes a memory with no note behind it right there', async () => {
    hooks.useEntity.mockReturnValue({ data: { ...row, content: whole, description: '' } });
    const { user } = render(<MemoryReader />);
    await user.click(screen.getByRole('button', { name: 'fix this memory' }));

    expect(screen.getByRole('button', { name: 'delete this memory' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'delete or hide it' })).toBeNull();
    expect(screen.queryByText(/still recall the words/)).toBeNull();
  });

  it('offers another try when the whole memory does not load', async () => {
    const refetch = vi.fn();
    hooks.useEntity.mockReturnValue({ error: new Error('It timed out'), refetch });
    const { user } = render(<MemoryReader />);

    expect(screen.getByRole('alert')).toHaveTextContent('It timed out.');
    expect(screen.getByRole('button', { name: 'fix this memory' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'try again' }));
    expect(refetch).toHaveBeenCalled();
  });

  it('looks further back when the newest things are all work, then says so', () => {
    const task = { id: 't1', entity_type: 'task', name: 'Work', metadata: {} };
    hooks.useEntity.mockReturnValue({ data: undefined });
    hooks.useEntities.mockReturnValue({ data: { entities: [task], total: 2 } });
    render(<MemoryReader />);

    const sizes = hooks.useEntities.mock.calls.map(([params]) => params.page_size);
    expect([...new Set(sizes)].slice(-3)).toEqual([50, 100, 200]);
    expect(screen.getByText(/your memories are further back/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'browse the rest' })).toBeInTheDocument();
  });
});
