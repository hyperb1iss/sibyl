import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Entity } from '@/lib/api/graph';
import { render, screen } from '@/test/utils';
import { TaskEdit } from './task-edit';

const update = vi.hoisted(() => vi.fn());

vi.mock('@/lib/hooks/graph', async original => ({
  ...(await original<typeof import('@/lib/hooks/graph')>()),
  useUpdateEntity: () => ({ mutateAsync: update, isPending: false }),
}));

function form(words: Partial<Entity>, onDone = vi.fn()) {
  const task = {
    id: 'task-1',
    entity_type: 'task',
    name: 'Fix the total',
    description: 'Fix the total',
    content: 'Fix the total',
    metadata: {},
    ...words,
  } as Entity;
  return <TaskEdit task={task} fill="" onDone={onDone} />;
}

const save = () => screen.getByRole('button', { name: 'save' });

describe('TaskEdit', () => {
  beforeEach(() => update.mockReset().mockResolvedValue(undefined));

  it("sends only what you changed, even when a teammate's edit arrives meanwhile", async () => {
    const own = { description: 'It adds tax twice.', content: 'The rounding is wrong too.' };
    const { user, rerender } = render(form(own));

    await user.type(screen.getByLabelText('title'), ' today');
    rerender(form({ ...own, content: 'Rewritten by somebody else.' }));
    await user.click(save());

    expect(update).toHaveBeenCalledExactlyOnceWith({
      id: 'task-1',
      updates: { name: 'Fix the total today' },
    });
  });

  it('sends the details along with a new summary, which the server would copy over them', async () => {
    const own = { description: 'It adds tax twice.', content: 'The rounding is wrong too.' };
    const { user } = render(form(own));

    await user.type(screen.getByLabelText('in short'), ' Sometimes.');
    await user.click(save());

    expect(update).toHaveBeenCalledExactlyOnceWith({
      id: 'task-1',
      updates: {
        description: 'It adds tax twice. Sometimes.',
        content: 'The rounding is wrong too.',
      },
    });
  });

  it('writes one text to both fields, so the old words are left in neither', async () => {
    const text = { description: 'It adds tax twice.', content: 'It adds tax twice.' };
    const { user } = render(form(text));

    const details = screen.getByLabelText('what needs doing');
    await user.clear(details);
    await user.type(details, 'It adds tax once.');
    await user.click(save());

    expect(update).toHaveBeenCalledExactlyOnceWith({
      id: 'task-1',
      updates: { description: 'It adds tax once.', content: 'It adds tax once.' },
    });
  });

  it('does not leave an old title behind as the text', async () => {
    const { user } = render(form({}));

    await user.type(screen.getByLabelText('title'), ' today');
    await user.click(save());

    expect(update).toHaveBeenCalledExactlyOnceWith({
      id: 'task-1',
      updates: { name: 'Fix the total today', description: '', content: '' },
    });
  });

  it('closes without saving when nothing changed', async () => {
    const onDone = vi.fn();
    const { user } = render(form({}, onDone));

    await user.click(save());

    expect(update).not.toHaveBeenCalled();
    expect(onDone).toHaveBeenCalledOnce();
  });
});
