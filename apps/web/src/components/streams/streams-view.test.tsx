import { act, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { TeamActivityItem } from '@/lib/api/activity';
import type { NetMessage } from '@/lib/api/net';
import { render, screen } from '@/test/utils';
import { StreamsView } from './streams-view';

vi.mock('@/components/dashboard', () => ({
  ConnectAgentModal: ({ open }: { open: boolean }) =>
    open ? <div data-testid="connect-modal" /> : null,
}));

const HOUR = 60 * 60_000;
const agoIso = (ms: number) => new Date(Date.now() - ms).toISOString();

function saved(id: string, ago: number, project = 'orders'): TeamActivityItem {
  return {
    kind: 'decision',
    id,
    title: `decision ${id}`,
    entity_type: 'decision',
    project_id: project,
    project_name: project,
    actor_id: 'ada',
    actor_name: 'Ada',
    actor_avatar_url: null,
    actor_kind: 'user',
    at: agoIso(ago),
    href: `/entities/${id}`,
  };
}

function said(id: string, ago: number, thread: string): NetMessage {
  return {
    id,
    channel: '#reviews',
    thread,
    kind: 'message',
    body: `about ${thread}`,
    project_id: null,
    author: { user_id: 'grace', name: 'Grace', email: null, agent: 'codex', session: null },
    api_key_id: null,
    decision_memory_id: null,
    created_at: agoIso(ago),
    cursor: id,
  };
}

const activity = (label: '24h' | '7d', recent: TeamActivityItem[], events = recent.length) => ({
  window: { since: agoIso((label === '24h' ? 24 : 168) * HOUR), until: agoIso(0), label },
  project_id: null,
  project_ids: null,
  actor_id: null,
  people: [],
  recent,
  project_totals: recent.length > 0 ? [{ project_id: recent[0].project_id, events }] : [],
  truncated: false,
});

let day: () => Response;
let week: TeamActivityItem[];
let messages: NetMessage[];
let asked: URL[];

beforeEach(() => {
  day = () => Response.json(activity('24h', [saved('d1', 60_000), saved('d2', 2 * HOUR)], 9));
  week = [];
  messages = [];
  asked = [];
  vi.stubGlobal(
    'matchMedia',
    vi.fn((media: string) => ({
      matches: media.includes('min-width: 1024px'),
      media,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
  );
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(private readonly tell: (entries: unknown[]) => void) {}
      observe() {
        this.tell([{ contentRect: { width: 800 } }]);
      }
      disconnect = vi.fn();
    }
  );
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string) => {
      const url = new URL(input, 'http://localhost');
      asked.push(url);
      if (url.pathname.endsWith('/activity/team'))
        return url.searchParams.get('window') === '24h'
          ? day()
          : Response.json(activity('7d', week));
      if (url.pathname.endsWith('/net/feed')) return Response.json({ messages, cursor: null });
      if (url.pathname.endsWith('/entities')) return Response.json({ entities: [], total: 0 });
      return Response.json({ detail: 'not here' }, { status: 404 });
    })
  );
  Element.prototype.scrollIntoView = vi.fn();
});

afterEach(() => vi.unstubAllGlobals());

const lane = (name: string) => screen.findByRole('toolbar', { name: `${name}, newest first` });

describe('StreamsView', () => {
  it('asks for the newest of every project and says how many more there were', async () => {
    render(<StreamsView />);

    expect(within(await lane('orders')).getByRole('button', { name: '7 more' })).toBeVisible();
    expect(
      asked.find(url => url.pathname.endsWith('/activity/team'))?.searchParams.get('per_project')
    ).toBe('40');
  });

  it('leaves out what was said before the day began', async () => {
    messages = [said('old', 40 * HOUR, 'last week'), said('new', HOUR, 'the launch')];
    render(<StreamsView />);

    expect(await lane('the launch')).toBeVisible();
    expect(screen.queryByText('last week')).not.toBeInTheDocument();
  });

  it('shows the week when the day was empty, and says so when that was too', async () => {
    day = () => Response.json(activity('24h', []));
    week = [saved('w1', 60 * HOUR)];
    const { unmount } = render(<StreamsView />);
    expect(await lane('orders')).toBeVisible();
    expect(screen.getByText('a week')).toBeInTheDocument();
    unmount();

    week = [];
    render(<StreamsView />);
    expect(await screen.findByText(/Nothing has moved this week/)).toBeVisible();
  });

  it('offers another try when it did not load', async () => {
    day = () => Response.json({ detail: 'no' }, { status: 500 });
    const { user } = render(<StreamsView />);
    const again = await screen.findByRole('button', { name: 'try again' });

    day = () => Response.json(activity('24h', [saved('d1', 60_000)]));
    await user.click(again);
    expect(await lane('orders')).toBeVisible();
  });

  it('is one stop for the tab key, with the arrows going along the lane', async () => {
    const { user } = render(<StreamsView />);
    const [newest, older] = within(await lane('orders')).getAllByRole('button', { name: /^Ada/ });
    expect([newest.tabIndex, older.tabIndex]).toEqual([0, -1]);

    act(() => newest.focus());
    await user.keyboard('{ArrowLeft}');
    expect(older).toHaveFocus();
    await user.keyboard('{ArrowLeft}');
    expect(older).toHaveFocus();
    await user.keyboard('{ArrowRight}');
    expect(newest).toHaveFocus();
  });

  it('opens beside the lanes, closes on Escape, and gives the focus back', async () => {
    messages = [said('m1', 60_000, 'the launch')];
    const { user } = render(<StreamsView />);
    await lane('the launch');
    const name = screen.getByRole('button', { name: /^the launch/ });

    await user.click(name);
    const panel = screen.getByRole('region', { name: 'the launch' });
    expect(panel).toHaveFocus();

    // Escape in the field keeps what is written in it.
    await user.type(within(panel).getByRole('textbox'), 'hold on{Escape}');
    expect(within(panel).getByRole('textbox')).toHaveValue('hold on');
    await user.keyboard('{Escape}');
    await waitFor(() => expect(panel).not.toBeInTheDocument());
    expect(name).toHaveFocus();
  });

  it('opens as a dialog where there is no room beside', async () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn((media: string) => ({
        matches: false,
        media,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      }))
    );
    const { user } = render(<StreamsView />);
    await lane('orders');
    const name = screen.getByRole('button', { name: /^orders/ });

    await user.click(name);
    expect(screen.getByRole('dialog', { name: 'orders' })).toBeVisible();
    expect(screen.getByText('7 more came before these')).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Close' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(name).toHaveFocus();
  });

  it('lets one more agent in', async () => {
    const { user } = render(<StreamsView />);
    await user.click(screen.getByRole('button', { name: 'connect an agent' }));
    expect(screen.getByTestId('connect-modal')).toBeInTheDocument();
  });
});
