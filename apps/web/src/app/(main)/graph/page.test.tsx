import { act } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';

const hooks = vi.hoisted(() => ({ useGraphPageState: vi.fn() }));

vi.mock('@/components/graph/use-graph-page-state', () => hooks);
vi.mock('@/components/graph/graph-canvas', () => ({ GraphCanvas: () => null }));
vi.mock('@/components/graph/graph-toolbar', () => ({
  GraphToolbar: () => null,
  KindFilter: () => null,
}));
vi.mock('@/components/layout/capture-memory-context', () => ({
  useCaptureMemory: () => ({ openCaptureMemory: vi.fn() }),
}));

import GraphPage from './page';

const waiting = {
  areas: [],
  data: undefined,
  focusProjects: false,
  graphData: { nodes: [], links: [] },
  graphError: null,
  isLoading: true,
  kinds: [],
  retry: vi.fn(),
  searchTerm: '',
  selectedNodeId: null,
  selectedTypes: [],
};

const headline = () => screen.getByRole('heading', { level: 1 });

describe('GraphPage', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    waiting.retry.mockReset();
    hooks.useGraphPageState.mockReturnValue(waiting);
  });
  afterEach(() => vi.useRealTimers());

  it('says so when a big map takes a while, and offers somewhere to go', () => {
    render(<GraphPage />);
    expect(headline()).toHaveTextContent('drawing it…');
    expect(screen.queryByRole('link', { name: 'Browse your memory' })).toBeNull();

    act(() => vi.advanceTimersByTime(6000));
    expect(headline()).toHaveTextContent('still drawing it…');
    expect(screen.getByRole('link', { name: 'Browse your memory' })).toHaveAttribute(
      'href',
      '/entities'
    );
  });

  it('says why a map did not load, and asks again in place', async () => {
    const reason = JSON.stringify({ error: 'unavailable', message: 'The graph is busy' });
    hooks.useGraphPageState.mockReturnValue({
      ...waiting,
      isLoading: false,
      graphError: new Error(reason),
    });
    const { user } = render(<GraphPage />);

    expect(headline()).toHaveTextContent("the graph didn't load.");
    expect(screen.getByText('The graph is busy.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'try again' }));
    expect(waiting.retry).toHaveBeenCalledOnce();
  });
});
