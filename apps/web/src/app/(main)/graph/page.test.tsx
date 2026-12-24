import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { hiveFrom } from '@/components/graph/hive/hive-data';
import { mapOf } from '@/components/graph/hive/hive-fixtures';
import type { GraphMap } from '@/lib/api/graph';
import { render, screen } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useGraphMap: vi.fn(),
  useHive: vi.fn(),
  openCaptureMemory: vi.fn(),
  selectedProjects: [] as string[],
  selected: null as string | null,
}));

vi.mock('@/components/graph/use-hive', () => ({ useHive: hooks.useHive }));
vi.mock('@/lib/hooks', async original => ({
  ...(await original<typeof import('@/lib/hooks')>()),
  useGraphMap: hooks.useGraphMap,
}));
vi.mock('@/lib/project-context', async original => ({
  ...(await original<typeof import('@/lib/project-context')>()),
  useProjectContext: () => ({ selectedProjects: hooks.selectedProjects }),
}));
vi.mock('next/navigation', async original => ({
  ...(await original<typeof import('next/navigation')>()),
  useSearchParams: () => new URLSearchParams(hooks.selected ? { selected: hooks.selected } : {}),
}));
vi.mock('@/components/layout/capture-memory-context', () => ({
  useCaptureMemory: () => ({ openCaptureMemory: hooks.openCaptureMemory }),
}));
vi.mock('@/components/graph/graph-entity-details', () => ({
  GraphEntityDetails: ({ entityId }: { entityId: string }) => <aside>open: {entityId}</aside>,
}));

import GraphPage from './page';

const map = mapOf([
  { name: 'Refund window', kind: 'decision', project: 'Orders' },
  { name: 'Refund by card', kind: 'task', project: 'Orders' },
  { name: 'Ship on friday', kind: 'task', project: 'Billing' },
  { name: 'refunds', kind: 'topic' },
  { name: 'shipping', kind: 'topic' },
]);
const nothing = { data: undefined, isLoading: false, error: null, refetch: vi.fn() };
const hive = {
  focus: vi.fn(),
  replay: vi.fn(),
  stopReplay: vi.fn(),
  step: vi.fn(),
  openNewest: vi.fn(),
  zoomBy: vi.fn(),
};

function showMap(data: GraphMap = map) {
  hooks.useGraphMap.mockReturnValue({ ...nothing, data });
}
const headline = () => screen.getByRole('heading', { level: 1 });
const asked = () => hooks.useHive.mock.lastCall?.[1];
const lit = () => asked().matches?.map((index: number) => map.names[index]) ?? null;
const kinds = () => within(screen.getByRole('region', { name: 'Kinds' }));

describe('GraphPage', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.clearAllMocks();
    hooks.selectedProjects = [];
    hooks.selected = null;
    window.history.replaceState(null, '', '/graph');
    hooks.useGraphMap.mockReturnValue(nothing);
    hooks.useHive.mockReturnValue({
      hive,
      failed: false,
      view: { data: hiveFrom(map), hovered: null, selected: null, focused: null, replay: null },
    });
  });
  afterEach(() => vi.useRealTimers());

  it('says so when a big map takes a while, and offers somewhere to go', () => {
    hooks.useGraphMap.mockReturnValue({ ...nothing, isLoading: true });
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
    hooks.useGraphMap.mockReturnValue({ ...nothing, error: new Error(reason) });
    const { user } = render(<GraphPage />);

    expect(headline()).toHaveTextContent("the graph didn't load.");
    expect(screen.getByText('The graph is busy.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'try again' }));
    expect(nothing.refetch).toHaveBeenCalledOnce();
  });

  it('keeps a map it has when a refresh of it fails', () => {
    hooks.useGraphMap.mockReturnValue({ ...nothing, data: map, error: new Error('busy') });
    render(<GraphPage />);
    expect(headline()).toHaveTextContent('three things.');
  });

  it('says what will land here while there is nothing yet', async () => {
    showMap(mapOf([]));
    const { user } = render(<GraphPage />);
    expect(headline()).toHaveTextContent('nothing to draw yet.');
    await user.click(screen.getByRole('button', { name: 'save a memory' }));
    expect(hooks.openCaptureMemory).toHaveBeenCalledWith('graph');
  });

  it('points to the list of memories where a browser cannot draw', () => {
    showMap();
    hooks.useHive.mockReturnValue({
      hive: null,
      failed: true,
      view: { data: null, hovered: null, selected: null, focused: null, replay: null },
    });
    render(<GraphPage />);
    expect(headline()).toHaveTextContent("this browser can't draw the map.");
    expect(screen.getByRole('link', { name: 'Browse your memory' })).toBeInTheDocument();
  });

  it('leaves topics out until they are asked for', async () => {
    showMap();
    const { user } = render(<GraphPage />);
    expect(headline()).toHaveTextContent('three things.');
    expect([...asked().hidden]).toEqual(['topic']);

    await user.click(kinds().getByRole('button', { name: 'add 2 topics' }));
    expect(headline()).toHaveTextContent('five things.');
    expect([...asked().hidden]).toEqual([]);
  });

  it('shows topics where there is nothing else', () => {
    showMap(mapOf([{ name: 'shipping', kind: 'topic' }]));
    render(<GraphPage />);
    expect(headline()).toHaveTextContent('one thing.');
  });

  it('lights what a search and the picked kinds have in common', async () => {
    showMap();
    const { user } = render(<GraphPage />);
    await user.type(screen.getByLabelText('Find on the map'), 'refund');
    expect(headline()).toHaveTextContent('two things called refund.');
    expect(lit()).toEqual(['Refund window', 'Refund by card']);

    await user.click(kinds().getByRole('button', { name: /^task/ }));
    expect(headline()).toHaveTextContent('1 task called refund.');
    expect(lit()).toEqual(['Refund by card']);

    await user.click(screen.getByRole('button', { name: 'Clear' }));
    expect(headline()).toHaveTextContent('2 tasks.');
    await user.click(kinds().getByRole('button', { name: /^task/ }));
    expect(lit()).toBeNull();
  });

  it('goes through the matches with Enter, and around again', async () => {
    showMap();
    const { user } = render(<GraphPage />);
    const find = screen.getByLabelText('Find on the map');
    await user.type(find, 'refund{Enter}');
    expect(screen.getByRole('complementary')).toHaveTextContent('open: id:Refund window');
    expect(window.location.search).toBe('?selected=id%3ARefund+window');
    await user.type(find, '{Enter}');
    expect(asked().selectedId).toBe('id:Refund by card');
    await user.type(find, '{Enter}');
    expect(asked().selectedId).toBe('id:Refund window');
  });

  it('opens a memory from the address, even one of a kind that is left out', () => {
    hooks.selected = 'id:shipping';
    showMap();
    render(<GraphPage />);
    expect(asked().selectedId).toBe('id:shipping');
    expect([...asked().hidden]).toEqual([]);
  });

  it('closes what is open with Escape, then goes back out', async () => {
    hooks.selected = 'id:Refund window';
    showMap();
    const { user } = render(<GraphPage />);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('complementary')).toBeNull();
    expect(window.location.search).toBe('');
    expect(hive.focus).not.toHaveBeenCalled();
    await user.keyboard('{Escape}');
    expect(hive.focus).toHaveBeenCalledWith(null);
  });

  it('answers to the keyboard', () => {
    showMap();
    render(<GraphPage />);
    const stage = screen.getByRole('application');
    fireEvent.keyDown(stage, { key: 'ArrowRight' });
    expect(hive.step).toHaveBeenCalledWith({ x: 1, y: 0 });
    fireEvent.keyDown(stage, { key: 'Enter' });
    expect(hive.openNewest).toHaveBeenCalledOnce();
    fireEvent.keyDown(stage, { key: '=', metaKey: true });
    expect(hive.zoomBy).not.toHaveBeenCalled();
  });

  it('flies to the project picked at the top of the page', async () => {
    showMap();
    const { rerender } = render(<GraphPage />);
    hooks.selectedProjects = ['project:Orders'];
    rerender(<GraphPage />);
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(hive.focus).toHaveBeenLastCalledWith('project:Orders');
    hooks.selectedProjects = [];
    rerender(<GraphPage />);
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(hive.focus).toHaveBeenLastCalledWith(null);
  });
});
