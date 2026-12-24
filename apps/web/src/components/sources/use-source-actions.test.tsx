import { QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { sourcesApi } from '@/lib/api/sources';
import { createTestQueryClient } from '@/test/utils';
import { useSourceActions } from './use-source-actions';

vi.mock('@/lib/api/sources', () => ({
  sourcesApi: { create: vi.fn(), crawl: vi.fn(), delete: vi.fn() },
}));
vi.mock('@/lib/websocket', () => ({ wsClient: { on: () => () => undefined } }));

const site = { name: 'Docs', url: 'https://docs.example.com/', crawl_depth: 5 };

function renderActions() {
  const client = createTestQueryClient();
  const { result } = renderHook(useSourceActions, {
    wrapper: ({ children }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });
  return () => result.current;
}

describe('useSourceActions', () => {
  beforeEach(() => vi.clearAllMocks());

  it('adds a source with its depth and starts reading it', async () => {
    vi.mocked(sourcesApi.create).mockResolvedValue({ id: 's1' } as never);
    vi.mocked(sourcesApi.crawl).mockResolvedValue({ source_id: 's1', status: 'queued' } as never);
    const actions = renderActions();
    await act(() => actions().add(site));
    expect(sourcesApi.create).toHaveBeenCalledWith(expect.objectContaining({ crawl_depth: 5 }));
    expect(sourcesApi.crawl).toHaveBeenCalledWith('s1');
    expect(actions().started.has('s1')).toBe(true);
  });

  it('counts a source as added even when reading it did not start', async () => {
    vi.mocked(sourcesApi.create).mockResolvedValue({ id: 's1' } as never);
    vi.mocked(sourcesApi.crawl).mockRejectedValue(new Error('No queue'));
    const actions = renderActions();
    await act(() => actions().add(site));
    expect(actions().started.has('s1')).toBe(false);
  });

  it('passes on the reason when a source was not added', async () => {
    vi.mocked(sourcesApi.create).mockRejectedValue(new Error('Already there'));
    const actions = renderActions();
    await expect(act(() => actions().add(site))).rejects.toThrow('Already there');
    expect(sourcesApi.crawl).not.toHaveBeenCalled();
  });

  it('says whether a source is gone', async () => {
    const actions = renderActions();
    vi.mocked(sourcesApi.delete).mockResolvedValue(undefined);
    await expect(act(() => actions().remove('s1', 'Docs'))).resolves.toBe(true);
    vi.mocked(sourcesApi.delete).mockRejectedValue(new Error('No'));
    await expect(act(() => actions().remove('s1', 'Docs'))).resolves.toBe(false);
  });
});
