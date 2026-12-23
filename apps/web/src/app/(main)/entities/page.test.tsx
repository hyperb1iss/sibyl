import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';

const apiServer = vi.hoisted(() => ({
  fetchEntities: vi.fn(),
  fetchStats: vi.fn(),
}));

const entitiesContent = vi.hoisted(() => vi.fn(() => <div data-testid="entities-content" />));

vi.mock('@/lib/api-server', () => apiServer);
vi.mock('./entities-content', () => ({
  EntitiesContent: entitiesContent,
}));

import EntitiesPage from './page';

describe('EntitiesPage', () => {
  it('leaves failed server data unknown for client-side recovery', async () => {
    apiServer.fetchEntities.mockRejectedValue(new Error('backend down'));
    apiServer.fetchStats.mockRejectedValue(new Error('backend down'));

    render(
      await EntitiesPage({
        searchParams: Promise.resolve({}),
      })
    );

    expect(screen.getByTestId('entities-content')).toBeInTheDocument();
    expect(entitiesContent).toHaveBeenCalledWith(
      expect.objectContaining({
        initialEntities: undefined,
        initialStats: undefined,
        search: '',
        page: 1,
        sortBy: 'updated_at',
        sortOrder: 'desc',
      }),
      undefined
    );
  });

  it.each([
    [undefined, []],
    ['all', []],
    ['p1,p2', ['p1', 'p2']],
  ])(
    'reads projects=%s as %j and says which projects its rows came from',
    async (projects, ids) => {
      apiServer.fetchEntities.mockResolvedValue({ entities: [] });
      render(await EntitiesPage({ searchParams: Promise.resolve({ projects }) }));

      expect(apiServer.fetchEntities).toHaveBeenLastCalledWith(
        expect.objectContaining({ project_ids: ids })
      );
      expect(entitiesContent).toHaveBeenLastCalledWith(
        expect.objectContaining({ initialProjectIds: ids }),
        undefined
      );
    }
  );
});
