import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useEpics, useEpicTasks, useProjects, useTasks } from './work-items';

interface ListBody {
  types: string[];
  epic?: string;
  limit: number;
  offset: number;
}

const ROWS = 1003;
const requests: ListBody[] = [];

/** Answers like `/search/explore`: a window of rows, and whether more follow. */
function explore(_url: string, init: RequestInit): Promise<Response> {
  const body = JSON.parse(String(init.body)) as ListBody;
  requests.push(body);
  const offset = body.offset ?? 0;
  const count = Math.min(body.limit, ROWS - offset);
  const entities = Array.from({ length: count }, (_, row) => ({
    id: `row_${offset + row}`,
    type: body.types[0],
    name: `Row ${offset + row}`,
    description: '',
    metadata: { status: offset + row < 3 ? 'todo' : 'done' },
  }));
  return Promise.resolve(
    Response.json({
      mode: 'list',
      filters: {},
      entities,
      total: count,
      actual_total: ROWS,
      has_more: offset + count < ROWS,
    })
  );
}

describe('lists that a page counts or searches', () => {
  beforeEach(() => {
    requests.length = 0;
    vi.stubGlobal('fetch', vi.fn(explore));
  });
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    ['the tasks of an epic', () => useEpicTasks('epic_1'), 'task', 'epic_1'],
    ['tasks', () => useTasks(), 'task', undefined],
    ['epics', () => useEpics(), 'epic', undefined],
    ['projects', () => useProjects({ includeArchived: true }), 'project', undefined],
  ])('reads %s to the last row', async (_name, useList, type, epic) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result } = renderHook(() => useList(), {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    await waitFor(() => expect(result.current.data).toBeDefined());

    const ids = result.current.data?.entities.map(row => row.id);
    expect(ids).toHaveLength(ROWS);
    expect(new Set(ids).size).toBe(ROWS);
    expect(result.current.data?.total).toBe(ROWS);
    expect(requests.map(body => [body.types, body.epic, body.offset])).toEqual([
      [[type], epic, 0],
      [[type], epic, 1000],
    ]);
  });
});
