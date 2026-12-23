import { describe, expect, it, vi } from 'vitest';
import type { Entity } from '@/lib/api/graph';
import { projectFilterTarget, render, screen } from '@/test/utils';
import { TaskFacts } from './task-facts';

const task: Entity = {
  id: 'task-1',
  entity_type: 'task',
  name: 'Ship the fix',
  description: '',
  content: '',
  category: null,
  languages: [],
  tags: [],
  metadata: { project_id: 'proj-a', due_date: '2026-12-30', estimated_hours: 3 },
  source_file: null,
  created_at: null,
  updated_at: null,
};

function facts(onSave = vi.fn().mockResolvedValue(undefined)) {
  const view = render(
    <TaskFacts
      task={task}
      projects={[{ id: 'proj-a', name: 'Alpha' }]}
      isDeleting={false}
      onSave={onSave}
      onDelete={vi.fn()}
    />
  );
  return { ...view, onSave };
}

describe('TaskFacts', () => {
  it('links to the task list scoped to the task project', () => {
    facts();

    const link = screen.getByRole('link', { name: 'everything on its board' });
    expect(projectFilterTarget(link.getAttribute('href'))).toEqual({
      pathname: '/tasks',
      projects: ['proj-a'],
    });
  });

  it('clears a field by sending null, which the server needs to forget it', async () => {
    const { user, onSave } = facts();

    await user.click(screen.getByRole('button', { name: /^Due/ }));
    await user.click(await screen.findByRole('button', { name: 'no date' }));

    expect(onSave).toHaveBeenCalledExactlyOnceWith('due_date', null);
  });

  it('keeps hours to numbers', async () => {
    const { user, onSave } = facts();

    await user.click(screen.getByText('details'));
    await user.click(screen.getByRole('button', { name: 'Hours expected: 3' }));
    const field = screen.getByRole('textbox', { name: 'Hours expected' });
    await user.clear(field);
    await user.type(field, 'a few{Enter}');
    expect(onSave).not.toHaveBeenCalled();

    await user.clear(field);
    await user.type(field, '2.5{Enter}');
    expect(onSave).toHaveBeenCalledExactlyOnceWith('estimated_hours', 2.5);
  });
});
