import { keepPreviousData, QueryClient } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type ArtifactRevision, artifactsApi } from '@/lib/api/artifacts';
import { queryKeys } from '@/lib/hooks/query-keys';
import { act, render, screen, within } from '@/test/utils';
import { ArtifactViewer } from './artifact-viewer';

const id = '2f9bda0a-dd71-4137-a6a4-47b689bf42fc';
const url = `/api/artifacts/${id}/3`;
const artifact: ArtifactRevision = {
  artifact_id: id,
  revision: 3,
  visibility: 'private',
  author_id: 'author',
  title: 'Field notes',
  content: 'A **private** draft',
  sha256: 'a'.repeat(64),
};

const request = vi.fn<typeof fetch>();

function setup(userId = 'author') {
  const client = new QueryClient({
    defaultOptions: { queries: { placeholderData: keepPreviousData, staleTime: 60_000 } },
  });
  client.setQueryData(queryKeys.auth.me, {
    user: { id: userId },
    organization: { id: 'org-1', name: 'Studio' },
  });
  return client;
}

beforeEach(() => {
  vi.stubGlobal('fetch', request.mockReset());
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('artifact revisions', () => {
  it('creates privately by default and forwards the expected revision on updates', async () => {
    request
      .mockResolvedValueOnce(Response.json(artifact))
      .mockResolvedValueOnce(Response.json(artifact));
    const body = { title: artifact.title, content: artifact.content };
    await artifactsApi.create(body);
    expect(request).toHaveBeenCalledWith(
      '/api/artifacts',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ ...body, visibility: 'private' }),
      })
    );
    const update = { ...body, artifact_id: id, expected_revision: 2, visibility: 'org' as const };
    await artifactsApi.create(update);
    expect(JSON.parse(String(request.mock.calls[1][1]?.body))).toEqual(update);
  });

  it('renders inert HTML and code, blocks embeds, and copies only the revision link', async () => {
    const content = [
      '## Résumé',
      '<img src="https://example.org/tracker">',
      '',
      '![alt](https://example.org/image) [unsafe](javascript:alert) [safe](https://example.org)',
      '',
      '```html',
      '<script>example()</script>',
      '```',
    ].join('\n');
    request.mockResolvedValueOnce(Response.json({ ...artifact, content, visibility: 'org' }));
    const { user, container } = render(<ArtifactViewer artifactId={id} revision={3} />, {
      queryClient: setup('reader'),
    });
    expect(screen.getByText('Loading artifact...')).toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: 'Résumé' })).toBeInTheDocument();
    expect(request).toHaveBeenCalledWith(
      url,
      expect.objectContaining({
        credentials: 'include',
        cache: 'no-store',
        signal: expect.any(AbortSignal),
      })
    );
    expect(container.querySelector('img,script,iframe')).toBeNull();
    expect(container.querySelector('pre code')).toHaveTextContent('<script>example()</script>');
    expect(screen.getByRole('link', { name: 'safe' })).toHaveAttribute(
      'rel',
      'noopener noreferrer nofollow'
    );
    expect(screen.queryByRole('link', { name: 'unsafe' })).toBeNull();
    expect(screen.queryByRole('tab', { name: 'Data' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Make private' })).toBeNull();
    await user.click(screen.getByRole('tab', { name: 'Plain text' }));
    expect(container.querySelector('pre')?.textContent).toBe(content);
    await user.click(screen.getByRole('button', { name: 'Copy link' }));
    expect(await navigator.clipboard.readText()).toBe(`${window.location.origin}/a/${id}/3`);
    expect(request).toHaveBeenCalledTimes(1);
  });

  it('requires author confirmation and changes visibility for only this revision', async () => {
    const shared = { ...artifact, visibility: 'org' };
    request
      .mockResolvedValueOnce(Response.json(artifact))
      .mockResolvedValueOnce(Response.json(shared))
      .mockResolvedValueOnce(Response.json(shared));
    const { user } = render(<ArtifactViewer artifactId={id} revision={3} />, {
      queryClient: setup(),
    });
    const share = { name: 'Share with organization' };
    await user.click(await screen.findByRole('button', share));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent('Studio');
    expect(dialog).toHaveTextContent('revision 3');
    expect(request).toHaveBeenCalledTimes(1);
    await user.click(within(dialog).getByRole('button', share));
    expect(await screen.findByRole('button', { name: 'Make private' })).toBeInTheDocument();
    expect(request).toHaveBeenNthCalledWith(
      2,
      url,
      expect.objectContaining({
        method: 'PATCH',
        body: JSON.stringify({ visibility: 'org' }),
      })
    );
  });

  it('never paints a cached answer before authorization, on denial, or while changing revisions', async () => {
    const queryClient = setup('reader');
    queryClient.setQueryData(queryKeys.artifacts.revision(id, 3, 'reader', 'org-1'), artifact);
    request
      .mockResolvedValueOnce(new Response('sensitive error details', { status: 403 }))
      .mockResolvedValueOnce(Response.json({ ...artifact, visibility: 'org' }))
      .mockResolvedValueOnce(new Response(null, { status: 404 }));
    const { user, rerender } = render(<ArtifactViewer artifactId={id} revision={3} />, {
      queryClient,
    });
    expect(screen.queryByText(artifact.title)).toBeNull();
    expect(await screen.findByText('Artifact unavailable')).toBeInTheDocument();
    expect(screen.queryByText(artifact.title)).toBeNull();
    expect(screen.queryByText('sensitive error details')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText(artifact.title)).toBeInTheDocument();
    rerender(<ArtifactViewer artifactId={id} revision={4} />);
    expect(screen.queryByText(artifact.title)).toBeNull();
    expect(await screen.findByText('Artifact unavailable')).toBeInTheDocument();
    expect(request).toHaveBeenCalledTimes(3);
  });

  it('hides a previously readable snapshot if the next access check fails', async () => {
    const queryClient = setup('reader');
    request
      .mockResolvedValueOnce(Response.json({ ...artifact, visibility: 'org' }))
      .mockResolvedValueOnce(new Response(null, { status: 404 }));
    render(<ArtifactViewer artifactId={id} revision={3} />, { queryClient });
    expect(await screen.findByText(artifact.title)).toBeInTheDocument();

    await act(() => queryClient.refetchQueries({ queryKey: ['artifacts'] }));
    expect(await screen.findByText('Artifact unavailable')).toBeInTheDocument();
    expect(screen.queryByText(artifact.title)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Copy link' })).toBeNull();
  });

  it('compares the adjacent revision on demand and keeps both sides inert', async () => {
    const current = 'Start\nnew\nMiddle\n<script>example()</script>\nEnd';
    const previous = {
      ...artifact,
      revision: 2,
      title: 'Earlier title',
      content: 'Start\nold\nMiddle\n<img src="https://example.org">\nEnd',
    };
    request
      .mockResolvedValueOnce(Response.json({ ...artifact, content: current }))
      .mockResolvedValueOnce(Response.json(previous))
      .mockResolvedValueOnce(new Response(null, { status: 404 }));
    const queryClient = setup();
    const { user, container } = render(<ArtifactViewer artifactId={id} revision={3} />, {
      queryClient,
    });
    const compare = await screen.findByRole('tab', { name: 'Compare' });
    expect(request).toHaveBeenCalledTimes(1);
    await user.click(compare);
    expect(await screen.findByText(previous.title)).toBeInTheDocument();
    expect(request).toHaveBeenNthCalledWith(
      2,
      `/api/artifacts/${id}/2`,
      expect.objectContaining({ cache: 'no-store', signal: expect.any(AbortSignal) })
    );
    expect(screen.getByText('+2')).toBeInTheDocument();
    expect(screen.getByText('-2')).toBeInTheDocument();
    expect(screen.getByText('Middle')).toBeInTheDocument();
    expect(container.querySelector('img,script,iframe')).toBeNull();
    await user.click(screen.getByRole('checkbox', { name: 'Changes only' }));
    expect(screen.queryByText('Middle')).toBeNull();
    expect(screen.getByText('old')).toBeInTheDocument();
    expect(screen.getByText('new')).toBeInTheDocument();

    const queryKey = queryKeys.artifacts.revision(id, 2, 'author', 'org-1');
    await act(() => queryClient.refetchQueries({ queryKey }));
    expect(await screen.findByText('Previous revision unavailable')).toBeInTheDocument();
    expect(screen.queryByText(previous.title)).toBeNull();
    expect(screen.queryByText('old')).toBeNull();
    expect(screen.getByText(artifact.title)).toBeInTheDocument();
  });

  it('keeps a private revision from another author out of the comparison', async () => {
    request
      .mockResolvedValueOnce(Response.json({ ...artifact, visibility: 'org' }))
      .mockResolvedValueOnce(Response.json({ ...artifact, revision: 2, title: 'Private draft' }));
    const { user } = render(<ArtifactViewer artifactId={id} revision={3} />, {
      queryClient: setup('reader'),
    });
    await user.click(await screen.findByRole('tab', { name: 'Compare' }));
    expect(await screen.findByText('Previous revision unavailable')).toBeInTheDocument();
    expect(screen.queryByText('Private draft')).toBeNull();
  });

  it('does not expose a cached previous revision on denial, retry or reopening', async () => {
    const queryClient = setup('reader');
    const shared = { ...artifact, visibility: 'org' };
    const previous = { ...shared, revision: 2, title: 'Hidden draft' };
    queryClient.setQueryData(queryKeys.artifacts.revision(id, 2, 'reader', 'org-1'), previous);
    request
      .mockResolvedValueOnce(Response.json(shared))
      .mockResolvedValueOnce(new Response('private title', { status: 403 }))
      .mockResolvedValueOnce(Response.json(previous))
      .mockResolvedValueOnce(new Response(null, { status: 404 }));
    const { user } = render(<ArtifactViewer artifactId={id} revision={3} />, { queryClient });
    const compare = await screen.findByRole('tab', { name: 'Compare' });
    await user.click(compare);
    expect(await screen.findByText('Previous revision unavailable')).toBeInTheDocument();
    expect(screen.queryByText(previous.title)).toBeNull();
    expect(screen.queryByText('private title')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText('No changes to the document text.')).toBeInTheDocument();
    expect(screen.getByText(previous.title)).toBeInTheDocument();
    await user.click(screen.getByRole('tab', { name: 'Preview' }));
    await user.click(compare);
    expect(await screen.findByText('Previous revision unavailable')).toBeInTheDocument();
    expect(screen.queryByText(previous.title)).toBeNull();
    expect(request).toHaveBeenCalledTimes(4);
  });

  it('drops the comparison on organization switch and rejects a mismatched response', async () => {
    const queryClient = setup();
    request
      .mockResolvedValueOnce(Response.json(artifact))
      .mockResolvedValueOnce(Response.json({ ...artifact, revision: 2, content: 'Old org' }))
      .mockResolvedValueOnce(Response.json({ ...artifact, title: 'New org' }))
      .mockResolvedValueOnce(Response.json({ ...artifact, revision: 1, title: 'Wrong revision' }));
    const { user } = render(<ArtifactViewer artifactId={id} revision={3} />, { queryClient });
    await user.click(await screen.findByRole('tab', { name: 'Compare' }));
    expect(await screen.findByText('Old org')).toBeInTheDocument();
    await act(() => {
      queryClient.setQueryData(queryKeys.auth.me, {
        user: { id: 'author' },
        organization: { id: 'org-2' },
      });
    });
    expect(await screen.findByText('New org')).toBeInTheDocument();
    expect(screen.queryByText('Old org')).toBeNull();
    expect(screen.getByRole('tab', { name: 'Preview' })).toHaveAttribute('aria-selected', 'true');
    await user.click(screen.getByRole('tab', { name: 'Compare' }));
    expect(await screen.findByText('Previous revision unavailable')).toBeInTheDocument();
    expect(screen.queryByText('Wrong revision')).toBeNull();
  });

  it('centers zero when the span of two finite chart values overflows', async () => {
    const huge = `1${'0'.repeat(308)}`;
    const content = [
      '| Name | Change |',
      '| --- | ---: |',
      `| Loss | -${huge} |`,
      `| Gain | ${huge} |`,
    ].join('\n');
    request.mockResolvedValueOnce(Response.json({ ...artifact, content }));
    const { user } = render(<ArtifactViewer artifactId={id} revision={3} />, {
      queryClient: setup(),
    });
    await user.click(await screen.findByRole('tab', { name: 'Data' }));
    const chart = screen.getByRole('figure', { name: 'Change' });
    expect(chart).toHaveTextContent(`Loss-${huge}Gain${huge}`);
    const tracks = chart.querySelectorAll('[aria-hidden="true"]');
    expect(tracks).toHaveLength(2);
    expect(tracks[0].firstElementChild).toHaveStyle({ left: '0%', width: '50%' });
    expect(tracks[1].firstElementChild).toHaveStyle({ left: '50%', width: '50%' });
    for (const track of tracks) expect(track.querySelector('span')).toHaveStyle({ left: '50%' });
  });

  it('explores actual Markdown tables locally and skips comparison on revision one', async () => {
    const content = [
      '## Latency',
      '| Region | Milliseconds | Change |',
      '| --- | ---: | ---: |',
      '| **West** | 12 | -4% |',
      '| East | 2 | 6% |',
      '',
      '## Status',
      '| Job | Status |',
      '| --- | --- |',
      '| ![Build](https://example.org/img) | [Done](https://example.org) |',
      '',
      '```markdown',
      '| Ignored | Example |',
      '| --- | --- |',
      '| Example | 5 |',
      '```',
    ].join('\n');
    request.mockResolvedValueOnce(Response.json({ ...artifact, revision: 1, content }));
    const { user, container } = render(<ArtifactViewer artifactId={id} revision={1} />, {
      queryClient: setup(),
    });
    await user.click(await screen.findByRole('tab', { name: 'Data' }));
    expect(screen.queryByRole('tab', { name: 'Compare' })).toBeNull();
    const tables = screen.getByRole('combobox', { name: 'Table' });
    expect(within(tables).getAllByRole('option')).toHaveLength(2);
    const sort = screen.getByRole('button', { name: 'Milliseconds' });
    await user.click(sort);
    expect(screen.getAllByRole('row')[1]).toHaveTextContent('East');
    await user.click(sort);
    expect(screen.getAllByRole('row')[1]).toHaveTextContent('West');
    await user.selectOptions(screen.getByRole('combobox', { name: 'Chart column' }), 'Change');
    expect(screen.getByRole('figure', { name: 'Change' })).toHaveTextContent('West-4%East6%');
    const search = screen.getByRole('searchbox');
    await user.type(search, 'EAST');
    expect(screen.getByText('1 of 2 rows')).toBeInTheDocument();
    expect(screen.queryByText('West')).toBeNull();
    await user.type(search, 'x');
    expect(screen.getByText('No matching rows')).toBeInTheDocument();
    await user.selectOptions(tables, '1');
    expect(screen.queryByRole('figure')).toBeNull();
    expect(screen.getByRole('cell', { name: 'Build' })).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'Done' })).toBeInTheDocument();
    expect(container.querySelector('img,script,iframe,a')).toBeNull();
    await user.click(screen.getByRole('tab', { name: 'Preview' }));
    expect(screen.getByRole('combobox', { name: 'Jump to section' })).toBeInTheDocument();
    expect(request).toHaveBeenCalledTimes(1);
  });
});
