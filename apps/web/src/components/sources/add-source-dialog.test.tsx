import { describe, expect, it, vi } from 'vitest';
import { sourcesApi } from '@/lib/api/sources';
import { render, screen, waitFor } from '@/test/utils';
import { AddSourceDialog } from './add-source-dialog';

vi.mock('@/lib/api/sources', () => ({ sourcesApi: { preview: vi.fn() } }));
vi.mocked(sourcesApi.preview).mockResolvedValue({
  url: 'https://docs.example.com/',
  title: 'Example',
  suggested_name: 'Example docs',
  domain: 'docs.example.com',
});

function open(kind: 'site' | 'folder', onAdd = vi.fn().mockResolvedValue(undefined)) {
  const onKind = vi.fn();
  const view = render(<AddSourceDialog kind={kind} onKind={onKind} onAdd={onAdd} />);
  return { ...view, onAdd, onKind };
}

describe('AddSourceDialog', () => {
  it('starts in the address field and needs nothing else', async () => {
    const { user, onAdd, onKind } = open('site');
    expect(screen.getByLabelText('address')).toHaveFocus();

    await user.keyboard('docs.example.com');
    await screen.findByText('Sibyl will call it Example docs.');
    await user.keyboard('{Enter}');

    expect(onAdd).toHaveBeenCalledWith({
      url: 'https://docs.example.com',
      name: 'Example docs',
      description: '',
      source_type: 'website',
      crawl_depth: 3,
      crawl_patterns: [],
      exclude_patterns: [],
    });
    await waitFor(() => expect(onKind).toHaveBeenCalledWith(null));
  });

  it('sends what was set behind more', async () => {
    const { user, onAdd } = open('site');
    await user.type(screen.getByLabelText('address'), 'docs.example.com');
    await user.click(screen.getByText('more'));
    await user.type(screen.getByLabelText('name'), 'Ours');
    await user.click(screen.getByRole('button', { name: '5' }));
    await user.type(screen.getByLabelText(/only read pages like/), '/docs/*{Enter}{Enter}/api/*');
    await user.type(screen.getByLabelText(/skip pages like/), '/blog/*');
    await user.click(screen.getByRole('button', { name: 'read it' }));

    expect(onAdd).toHaveBeenCalledWith(
      expect.objectContaining({
        name: 'Ours',
        crawl_depth: 5,
        crawl_patterns: ['/docs/*', '/api/*'],
        exclude_patterns: ['/blog/*'],
      })
    );
  });

  it('says so when that is not an address, and adds nothing', async () => {
    const { user, onAdd } = open('site');
    await user.type(screen.getByLabelText('address'), 'our docs{Enter}');
    expect(screen.getByRole('alert')).toHaveTextContent("That isn't an address");
    expect(onAdd).not.toHaveBeenCalled();
  });

  it('stays open with the reason when the source was not added', async () => {
    const onAdd = vi.fn().mockRejectedValue(new Error('That site is added already'));
    const { user, onKind } = open('site', onAdd);
    await user.type(screen.getByLabelText('address'), 'docs.example.com{Enter}');
    expect(await screen.findByRole('alert')).toHaveTextContent('That site is added already');
    expect(screen.getByLabelText('address')).toHaveValue('docs.example.com');
    expect(onKind).not.toHaveBeenCalled();
  });

  it('adds a folder by its path and names it after the last part', async () => {
    const { user, onAdd } = open('folder');
    await user.type(screen.getByLabelText('folder'), '/srv/acme/runbooks{Enter}');
    expect(onAdd).toHaveBeenCalledWith({
      url: 'file:///srv/acme/runbooks',
      name: 'runbooks',
      description: '',
      source_type: 'local',
    });
  });
});
