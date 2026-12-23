import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { TaskSummary } from '@/lib/api/work-items';
import { render, screen } from '@/test/utils';
import { ProjectEdit } from './project-edit';

const update = vi.hoisted(() => vi.fn());

vi.mock('@/lib/hooks', async original => ({
  ...(await original<typeof import('@/lib/hooks')>()),
  useUpdateEntity: () => ({ mutateAsync: update, isPending: false }),
}));

function form(project: Partial<TaskSummary>) {
  const full = {
    id: 'project-1',
    type: 'project',
    name: 'Storefront',
    description: 'The shop',
    metadata: { repository_url: 'https://example.com/shop' },
    ...project,
  } as TaskSummary;
  const nothing = () => {};
  return (
    <ProjectEdit
      project={full}
      fill=""
      archived={false}
      onDone={nothing}
      onArchive={nothing}
      onDelete={nothing}
    />
  );
}

describe('ProjectEdit', () => {
  beforeEach(() => update.mockReset().mockResolvedValue(undefined));

  it("sends only what you changed, even when a teammate's edit arrives meanwhile", async () => {
    const { user, rerender } = render(form({}));

    const name = screen.getByLabelText('name');
    await user.clear(name);
    await user.type(name, 'Shop');
    rerender(
      form({ description: 'Rewritten', metadata: { repository_url: 'https://example.com/new' } })
    );
    await user.click(screen.getByRole('button', { name: 'save' }));

    expect(update).toHaveBeenCalledExactlyOnceWith({ id: 'project-1', updates: { name: 'Shop' } });
  });

  it('does not leave an old name behind as the description', async () => {
    const { user } = render(form({ description: 'Storefront' }));

    await user.type(screen.getByLabelText('name'), ' 2');
    await user.click(screen.getByRole('button', { name: 'save' }));

    expect(update).toHaveBeenCalledExactlyOnceWith({
      id: 'project-1',
      updates: { name: 'Storefront 2', description: '' },
    });
  });
});
