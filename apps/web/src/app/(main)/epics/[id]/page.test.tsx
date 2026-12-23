import { act, Suspense } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';

const hooks = vi.hoisted(() => ({ useEpic: vi.fn(), useEpicTasks: vi.fn(), useProjects: vi.fn() }));
vi.mock('@/lib/hooks', () => hooks);
vi.mock('@/components/layout/breadcrumb', () => ({ EntityBreadcrumb: () => null }));

import EpicDetailPage from './page';

async function open() {
  await act(async () => {
    render(
      <Suspense>
        <EpicDetailPage params={Promise.resolve({ id: 'e1' })} />
      </Suspense>
    );
  });
}

describe('EpicDetailPage', () => {
  beforeEach(() => {
    hooks.useEpic.mockReturnValue({
      data: { id: 'e1', entity_type: 'epic', name: 'Offline', content: '', metadata: {} },
    });
    hooks.useProjects.mockReturnValue({ data: undefined });
  });

  it('lists every task, however many there are', async () => {
    const entities = Array.from({ length: 30 }, (_, n) => ({
      id: `t${n}`,
      type: 'task',
      name: `Task ${n}`,
      metadata: { status: 'todo' },
    }));
    hooks.useEpicTasks.mockReturnValue({ data: { entities } });
    await open();

    expect(screen.getAllByRole('link', { name: /Task \d+/ })).toHaveLength(30);
  });

  it("doesn't call an epic empty when its tasks failed to load", async () => {
    hooks.useEpicTasks.mockReturnValue({ error: new Error('The server had a problem') });
    await open();

    expect(screen.getByText("Couldn't load its tasks")).toBeInTheDocument();
    expect(screen.queryByText('no tasks in it yet.')).toBeNull();
  });
});
