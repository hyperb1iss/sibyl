import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';
import { EditableTags } from './editable-tags';
import { EditableText } from './editable-text';

describe('EditableText', () => {
  it('saves on Enter and shows the new words before the refetch lands', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    const { user } = render(<EditableText label="Branch" value="main" onSave={onSave} />);

    await user.click(screen.getByRole('button', { name: 'Branch: main' }));
    const field = screen.getByRole('textbox', { name: 'Branch' });
    await user.clear(field);
    await user.type(field, 'fix/clock{Enter}');

    expect(onSave).toHaveBeenCalledExactlyOnceWith('fix/clock');
    expect(await screen.findByRole('button', { name: 'Branch: fix/clock' })).toBeInTheDocument();
  });

  it('keeps what you typed when the save fails', async () => {
    const onSave = vi.fn().mockRejectedValue(new Error('offline'));
    const { user } = render(<EditableText label="Branch" value="" onSave={onSave} />);

    await user.click(screen.getByRole('button', { name: /Branch/ }));
    await user.type(screen.getByRole('textbox', { name: 'Branch' }), 'fix/clock{Enter}');

    expect(screen.getByRole('textbox', { name: 'Branch' })).toHaveValue('fix/clock');
  });

  it('drops the edit on Escape', async () => {
    const onSave = vi.fn();
    const { user } = render(<EditableText label="Branch" value="main" onSave={onSave} />);

    await user.click(screen.getByRole('button', { name: 'Branch: main' }));
    await user.type(screen.getByRole('textbox', { name: 'Branch' }), '-2{Escape}');

    expect(screen.getByRole('button', { name: 'Branch: main' })).toBeInTheDocument();
    expect(onSave).not.toHaveBeenCalled();
  });
});

describe('EditableTags', () => {
  it('adds a second word on top of the first, not in place of it', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    const { user } = render(<EditableTags values={['go']} addLabel="add a tag" onSave={onSave} />);

    await user.click(screen.getByRole('button', { name: 'add a tag' }));
    await user.type(screen.getByRole('textbox', { name: 'add a tag' }), 'redis{Enter}rust{Enter}');

    expect(onSave.mock.calls).toEqual([[['go', 'redis']], [['go', 'redis', 'rust']]]);
  });

  it('puts a word back when removing it fails', async () => {
    const onSave = vi.fn().mockRejectedValue(new Error('offline'));
    const { user } = render(<EditableTags values={['go']} onSave={onSave} />);

    await user.click(screen.getByRole('button', { name: 'Remove go' }));

    expect(await screen.findByText('go')).toBeInTheDocument();
  });
});
