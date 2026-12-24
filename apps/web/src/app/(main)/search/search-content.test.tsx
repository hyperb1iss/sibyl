import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { SearchResponse } from '@/lib/api';
import { render, screen } from '@/test/utils';
import { SearchContent } from './search-content';

const hooks = vi.hoisted(() => ({
  searchParams: new URLSearchParams(),
  projectContext: { selectedProjects: ['a'], isAll: false, scopeReady: true },
  useSearch: vi.fn((_params: Record<string, unknown>, _options?: Record<string, unknown>) => ({
    data: undefined as SearchResponse | undefined,
    isLoading: false,
    error: null,
  })),
}));

vi.mock('@/lib/project-context', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/project-context')>()),
  useProjectContext: () => hooks.projectContext,
}));

vi.mock('next/navigation', () => ({ useSearchParams: () => hooks.searchParams }));

vi.mock('@/components/memory/use-people', () => ({
  usePeople: () => new Map([['user-1', { user_id: 'user-1', name: 'Ada' }]]),
  useProjectNames: () => new Map([['a', 'Billing']]),
}));

vi.mock('@/lib/hooks', () => ({
  useCodeExamples: () => ({ data: undefined, isLoading: false, error: null }),
  useRAGHybridSearch: () => ({ data: undefined, isLoading: false, error: null }),
  useSearch: hooks.useSearch,
  useSources: () => ({ data: { entities: [] } }),
  useStats: () => ({
    data: {
      entity_counts: {
        pattern: 3,
        procedure: 2,
        rule: 1,
        template: 1,
        task: 4,
        episode: 5,
        topic: 1,
      },
    },
  }),
}));

function renderSearch(search = '') {
  hooks.searchParams = new URLSearchParams(search);
  window.history.replaceState(null, '', `/search?${search}`);
  return render(<SearchContent />);
}

describe('SearchContent', () => {
  beforeEach(() => {
    hooks.useSearch.mockClear();
    hooks.useSearch.mockReturnValue({ data: undefined, isLoading: false, error: null });
    hooks.projectContext = { selectedProjects: ['a'], isAll: false, scopeReady: true };
  });

  it('scopes every memory search lane to all selected projects', () => {
    hooks.projectContext.selectedProjects = ['a', 'b'];
    renderSearch('q=telescope');
    for (const [params, options] of hooks.useSearch.mock.calls) {
      expect(params).toMatchObject({ project_ids: ['a', 'b'] });
      expect(options).toMatchObject({ keepPreviousResults: false });
    }
    expect(screen.getByText(/in two projects/)).toBeInTheDocument();
  });

  it('names every project and omits selection filters', () => {
    hooks.projectContext = { selectedProjects: [], isAll: true, scopeReady: true };
    renderSearch('q=telescope');
    for (const [params] of hooks.useSearch.mock.calls) {
      expect(params).toMatchObject({ project_ids: undefined });
    }
    expect(screen.getByText(/in every project/)).toBeInTheDocument();
  });

  it('labels organization documents when an explicit source adds them to scoped search', () => {
    hooks.useSearch.mockReturnValue({
      data: {
        results: [],
        total: 0,
        query: 'telescope',
        filters: { document_scope: 'organization' },
      },
      isLoading: false,
      error: null,
    });
    renderSearch('q=telescope');
    expect(screen.getByText(/in one project and your organization's docs/)).toBeInTheDocument();
  });

  it('does not fetch until a project selection is ready', () => {
    hooks.projectContext = { selectedProjects: [], isAll: false, scopeReady: false };
    renderSearch('q=telescope');
    for (const [, options] of hooks.useSearch.mock.calls) {
      expect(options).toMatchObject({ enabled: false });
    }
  });

  it('keeps document search out of knowledge type filters', () => {
    renderSearch();

    expect(screen.getByRole('tab', { name: /docs/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /document/i })).not.toBeInTheDocument();
  });

  it('uses unified search for all mode', () => {
    renderSearch('q=surreal');

    expect(hooks.useSearch).toHaveBeenCalledWith(
      expect.objectContaining({
        query: 'surreal',
        include_documents: true,
        include_graph: true,
        include_raw_memory: true,
        memory_scope: 'private',
      }),
      expect.objectContaining({ enabled: true })
    );
  });

  it('keeps the note filters behind one button', async () => {
    const { user } = renderSearch('q=surreal');

    expect(screen.queryByLabelText(/people/i)).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'filter' }));

    expect(screen.getByLabelText(/source id/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/people/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/labels/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/happened after/i)).toBeInTheDocument();
  });

  it('prepares raw-memory-only search for memory mode', () => {
    renderSearch('q=surreal');

    expect(hooks.useSearch).toHaveBeenCalledWith(
      expect.objectContaining({
        query: 'surreal',
        types: ['raw_memory'],
        include_documents: false,
        include_graph: false,
        include_raw_memory: true,
      }),
      expect.objectContaining({ enabled: false })
    );
  });

  it('uses graph-only search for knowledge mode', () => {
    renderSearch('q=surreal');

    expect(hooks.useSearch).toHaveBeenCalledWith(
      expect.objectContaining({
        query: 'surreal',
        include_documents: false,
        include_graph: true,
      }),
      expect.any(Object)
    );
  });

  it('opens the filters by itself when the address sets one, and searches with it', () => {
    renderSearch('q=surreal&people=ada,nova&after=2026-12-01');

    expect(screen.getByRole('button', { name: /filter/, expanded: true })).toHaveTextContent('2');
    expect(screen.getByLabelText('people')).toHaveValue('ada,nova');
    expect(hooks.useSearch).toHaveBeenCalledWith(
      expect.objectContaining({
        participants: ['ada', 'nova'],
        occurred_after: '2026-12-01T00:00:00Z',
      }),
      expect.objectContaining({ enabled: true })
    );
  });

  it('writes the question, the place to look and the filters to the address', async () => {
    const { user } = renderSearch('projects=a');

    await user.type(screen.getByRole('textbox', { name: 'Search' }), 'late refunds{Enter}');
    await user.click(screen.getByRole('button', { name: 'filter' }));
    await user.type(screen.getByLabelText('labels'), 'launch{Enter}');
    await user.click(screen.getByRole('tab', { name: 'raw notes' }));

    expect(Object.fromEntries(new URLSearchParams(window.location.search))).toEqual({
      projects: 'a',
      q: 'late refunds',
      labels: 'launch',
      mode: 'memory',
    });
  });

  it('drops the task status along with the task kind', async () => {
    const { user } = renderSearch('q=refund&mode=knowledge&types=task&status=doing');

    await user.click(screen.getByRole('button', { name: /^task/, pressed: true }));

    expect(window.location.search).toBe('?q=refund&mode=knowledge');
  });

  it('leads with what was found and says who saved it', () => {
    hooks.useSearch.mockReturnValue({
      data: {
        results: [
          {
            id: 'error_pattern_1',
            type: 'error_pattern',
            name: 'Late refunds reopen a closed month',
            content: 'The <mark>refund</mark> date is local.',
            score: 1,
            source: null,
            url: null,
            result_origin: 'graph',
            metadata: { created_by: 'user-1', project_id: 'a' },
          },
        ],
        total: 1,
        query: 'refund',
        filters: {},
      },
      isLoading: false,
      error: null,
    });
    renderSearch('q=refund');

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('one thing about refund.');
    expect(
      screen.getByRole('link', { name: 'Late refunds reopen a closed month' })
    ).toHaveAttribute('href', '/entities/error_pattern_1');
    expect(screen.getByRole('img', { name: 'gotcha' })).toBeInTheDocument();
    expect(screen.getByText('Billing')).toBeInTheDocument();
    expect(screen.getByRole('article')).toHaveTextContent('Billing, Ada');
  });

  describe('with more results than the first 12', () => {
    const find = (query: string, total: number) =>
      hooks.useSearch.mockReturnValue({
        data: {
          results: Array.from({ length: total }, (_, index) => ({
            id: `${query}-${index + 1}`,
            type: 'decision',
            name: `${query} ${index + 1}`,
            content: '',
            score: 1,
            source: null,
            url: null,
            result_origin: 'graph' as const,
            metadata: {},
          })),
          total,
          query,
          filters: {},
        },
        isLoading: false,
        error: null,
      });

    it('shows 12, then the rest, and moves focus to the first of them', async () => {
      find('refund', 15);
      const { user } = renderSearch('q=refund');
      expect(screen.getAllByRole('article')).toHaveLength(12);

      await user.click(screen.getByRole('button', { name: 'show 3 more' }));

      expect(screen.getAllByRole('article')).toHaveLength(15);
      expect(screen.queryByRole('button', { name: /more$/ })).not.toBeInTheDocument();
      expect(screen.getByRole('link', { name: 'refund 13' })).toHaveFocus();
    });

    it('folds again for a new question', async () => {
      find('refund', 15);
      const { user, rerender } = renderSearch('q=refund');
      await user.click(screen.getByRole('button', { name: 'show 3 more' }));

      find('invoice', 14);
      hooks.searchParams = new URLSearchParams('q=invoice');
      rerender(<SearchContent />);

      expect(screen.getAllByRole('article')).toHaveLength(12);
      expect(screen.getByRole('button', { name: 'show 2 more' })).toBeInTheDocument();
    });

    it('has no button when 12 is all there is', () => {
      find('refund', 12);
      renderSearch('q=refund');
      expect(screen.getAllByRole('article')).toHaveLength(12);
      expect(screen.queryByRole('button', { name: /more$/ })).not.toBeInTheDocument();
    });
  });

  it('says what to try when nothing matches', () => {
    hooks.useSearch.mockReturnValue({
      data: { results: [], total: 0, query: 'xyz', filters: {} },
      isLoading: false,
      error: null,
    });
    renderSearch('q=xyz&mode=knowledge&types=decision');

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('nothing about xyz.');
    expect(screen.getByRole('button', { name: 'turn off the filter' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'look in everything' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'look in every project' })).toBeInTheDocument();
  });
});
