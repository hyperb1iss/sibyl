import { QueryClientProvider } from '@tanstack/react-query';
import { renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { createTestQueryClient } from '@/test/utils';

const applyCorrection = vi.hoisted(() => vi.fn().mockResolvedValue({ applied: true }));

vi.mock('../api/memory', async original => {
  const actual = await original<typeof import('../api/memory')>();
  return {
    ...actual,
    memoryApi: {
      ...actual.memoryApi,
      inspect: { ...actual.memoryApi.inspect, applyCorrection },
    },
  };
});

import { useApplyMemoryCorrection } from './memory';
import { queryKeys } from './query-keys';

describe('useApplyMemoryCorrection', () => {
  it('refreshes the memories and the graph, which a corrected note can leave', async () => {
    const queryClient = createTestQueryClient();
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    const { result } = renderHook(() => useApplyMemoryCorrection(), {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
      ),
    });

    await result.current.mutateAsync({ sourceId: 'raw-1', request: { action: 'delete' } });

    for (const queryKey of [queryKeys.entities.all, queryKeys.graph.all, queryKeys.memory.all]) {
      expect(invalidate).toHaveBeenCalledWith({ queryKey });
    }
  });
});
