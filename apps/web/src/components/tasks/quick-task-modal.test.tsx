import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';
import { QuickTaskModal } from './quick-task-modal';

const projects = [
  { id: 'proj-a', name: 'Alpha' },
  { id: 'proj-b', name: 'Beta' },
];
const epics = [
  { id: 'epic-a', name: 'Alpha launch', projectId: 'proj-a' },
  { id: 'epic-b', name: 'Beta launch', projectId: 'proj-b' },
];

function open(props: Partial<Parameters<typeof QuickTaskModal>[0]> = {}) {
  const onSubmit = vi.fn();
  const onClose = vi.fn();
  const view = render(
    <QuickTaskModal
      isOpen
      onClose={onClose}
      onSubmit={onSubmit}
      projects={projects}
      epics={epics}
      {...props}
    />
  );
  return { ...view, onSubmit, onClose };
}

describe('QuickTaskModal', () => {
  it('makes a task from a title and Enter alone', async () => {
    const { user, onSubmit } = open({ defaultProjectId: 'proj-a' });

    expect(screen.getByRole('textbox', { name: 'Task title' })).toHaveFocus();
    await user.keyboard('  Fix the clock  {Enter}');

    expect(onSubmit).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({
        title: 'Fix the clock',
        priority: undefined,
        projectId: 'proj-a',
        epicId: undefined,
        assignees: undefined,
      })
    );
  });

  it('will not make a task without a title', async () => {
    const { user, onSubmit } = open();

    expect(screen.getByRole('button', { name: 'Create Task' })).toBeDisabled();
    await user.keyboard('   {Enter}');

    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('sends what is behind more, and submits from the text area', async () => {
    const { user, onSubmit } = open();

    await user.keyboard('Fix the clock');
    await user.click(screen.getByRole('radio', { name: 'high' }));
    await user.click(screen.getByRole('button', { name: 'more' }));
    await user.type(screen.getByRole('textbox', { name: /who has it/ }), 'Ada, , Grace');
    await user.type(screen.getByRole('textbox', { name: 'what it takes' }), 'Read the drift log');
    await user.keyboard('{Control>}{Enter}{/Control}');

    expect(onSubmit).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({
        priority: 'high',
        description: 'Read the drift log',
        assignees: ['Ada', 'Grace'],
      })
    );
  });

  it('drops an epic that belongs to another project', async () => {
    const { user, onSubmit } = open({ defaultProjectId: 'proj-b', defaultEpicId: 'epic-a' });

    await user.type(screen.getByRole('textbox', { name: 'Task title' }), 'Fix the clock{Enter}');

    expect(onSubmit).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ projectId: 'proj-b', epicId: undefined })
    );
  });

  it('closes on Escape', async () => {
    const { user, onClose } = open();
    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledOnce();
  });
});
