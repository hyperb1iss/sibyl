import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useGraphMap } from './graph';
import { queryKeys } from './query-keys';

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('useGraphMap', () => {
  it('shows the map at once hours later, while a new one is on its way', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const client = new QueryClient();
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    let answer: (response: Response) => void = () => undefined;
    const fetched = vi.fn(async () => Response.json({ total_nodes: 1 }));
    vi.stubGlobal('fetch', fetched);
    const first = renderHook(() => useGraphMap(), { wrapper });
    await waitFor(() => expect(first.result.current.data).toEqual({ total_nodes: 1 }));
    first.unmount();

    // Somebody saves something, and hours go by before anyone looks again.
    await client.invalidateQueries({ queryKey: queryKeys.graph.all });
    await vi.advanceTimersByTimeAsync(5 * 60 * 60_000);
    fetched.mockImplementation(
      () =>
        new Promise<Response>(resolve => {
          answer = resolve;
        })
    );
    const again = renderHook(() => useGraphMap(), { wrapper });
    expect(again.result.current.data).toEqual({ total_nodes: 1 });
    await waitFor(() => expect(fetched).toHaveBeenCalledTimes(2));

    answer(Response.json({ total_nodes: 2 }));
    await waitFor(() => expect(again.result.current.data).toEqual({ total_nodes: 2 }));
    client.clear();
  });
});
