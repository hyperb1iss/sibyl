import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { EntityListResponse } from '@/lib/api';
import { render } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useEntities: vi.fn(),
  useStats: vi.fn(),
  useProjectFilters: vi.fn(),
}));
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock('@/lib/hooks', () => hooks);
vi.mock('@/lib/project-context', () => hooks);
vi.mock('@/components/layout/capture-memory-context', () => ({
  useCaptureMemory: () => ({ openCaptureMemory: vi.fn() }),
}));
vi.mock('@/components/memory/use-people', () => ({
  usePeople: () => new Map(),
  useProjectNames: () => new Map(),
}));

import { EntitiesContent } from './entities-content';

const rows = { entities: [], total: 0 } as unknown as EntityListResponse;

/** The rows the list starts from, for a server that read `asked` and a browser showing `shown`. */
function startsFrom(asked: string[], shown: string[] | undefined) {
  hooks.useProjectFilters.mockReturnValue(shown);
  render(
    <EntitiesContent
      initialEntities={rows}
      initialProjectIds={asked}
      search=""
      page={1}
      sortBy="updated_at"
      sortOrder="desc"
    />
  );
  return hooks.useEntities.mock.lastCall?.[1];
}

describe('EntitiesContent', () => {
  beforeEach(() => {
    hooks.useEntities.mockReturnValue({ data: undefined, isLoading: true });
    hooks.useStats.mockReturnValue({ data: undefined });
  });

  it("starts from the server's rows only when they are for the projects on screen", () => {
    expect(startsFrom([], undefined)).toBe(rows);
    expect(startsFrom(['p1'], ['p1'])).toBe(rows);
    // The address named no project, but this browser remembers one.
    expect(startsFrom([], ['p1'])).toBeUndefined();
  });

  it('asks for memories only, until somebody picks a kind', () => {
    const askedWith = (typeFilter?: string) => {
      render(
        <EntitiesContent
          initialProjectIds={[]}
          typeFilter={typeFilter}
          search=""
          page={1}
          sortBy="updated_at"
          sortOrder="desc"
        />
      );
      return hooks.useEntities.mock.lastCall?.[0];
    };

    expect(askedWith().exclude_types).toContain('task');
    expect(askedWith('task')).toMatchObject({ entity_type: 'task', exclude_types: undefined });
  });
});
