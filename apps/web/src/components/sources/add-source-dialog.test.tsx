import { describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@/test/utils';
import { AddSourceDialog } from './add-source-dialog';

function open(onAdd = vi.fn().mockResolvedValue(undefined)) {
  const onOpenChange = vi.fn();
  const view = render(<AddSourceDialog open onOpenChange={onOpenChange} onAdd={onAdd} />);
  return { ...view, onAdd, onOpenChange };
}

describe('AddSourceDialog', () => {
  it('starts in the folder field and names the source after the last part of the path', async () => {
    const { user, onAdd, onOpenChange } = open();
    expect(screen.getByLabelText('folder')).toHaveFocus();

    await user.keyboard('/srv/acme/runbooks{Enter}');

    expect(onAdd).toHaveBeenCalledWith({
      url: 'file:///srv/acme/runbooks',
      name: 'runbooks',
      description: '',
    });
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });

  it('sends what was set behind more', async () => {
    const { user, onAdd } = open();
    await user.type(screen.getByLabelText('folder'), '/srv/acme/runbooks');
    await user.click(screen.getByText('more'));
    await user.type(screen.getByLabelText('name'), 'Ours');
    await user.type(screen.getByLabelText('what it is good for'), 'Incidents');
    await user.click(screen.getByRole('button', { name: 'read it' }));

    expect(onAdd).toHaveBeenCalledWith(
      expect.objectContaining({ name: 'Ours', description: 'Incidents' })
    );
  });

  it('stays open with the reason when the source was not added', async () => {
    const { user, onOpenChange } = open(
      vi.fn().mockRejectedValue(new Error('That folder is added already'))
    );
    await user.type(screen.getByLabelText('folder'), '/srv/notes{Enter}');
    expect(await screen.findByRole('alert')).toHaveTextContent('That folder is added already');
    expect(screen.getByLabelText('folder')).toHaveValue('/srv/notes');
    expect(onOpenChange).not.toHaveBeenCalled();
  });
});
