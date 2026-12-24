import { act, fireEvent, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { TeamActivityItem } from '@/lib/api/activity';
import { NET_STREAM_LIMIT, type NetMessage, type NetThread } from '@/lib/api/net';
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

let day: (url: URL) => Response | Promise<Response>;
let week: () => Response;
let messages: NetMessage[];
let threads: Partial<NetThread>[];
let isFeedDown: boolean;
let asked: URL[];

beforeEach(() => {
  day = () => Response.json(activity('24h', [saved('d1', 60_000), saved('d2', 2 * HOUR)], 9));
  week = () => Response.json(activity('7d', []));
  messages = [];
  threads = [];
  isFeedDown = false;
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
        return url.searchParams.get('window') === '24h' ? day(url) : week();
      if (url.pathname.endsWith('/net/threads')) return Response.json({ threads });
      if (url.pathname.endsWith('/net/feed') && isFeedDown)
        return Response.json({ detail: 'no' }, { status: 500 });
      if (url.pathname.endsWith('/net/feed'))
        return Response.json({
          messages: messages.slice(-Number(url.searchParams.get('limit'))),
          cursor: null,
        });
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
    week = () => Response.json(activity('7d', [saved('w1', 60 * HOUR)]));
    const { unmount } = render(<StreamsView />);
    expect(await lane('orders')).toBeVisible();
    expect(screen.getByText('a week')).toBeInTheDocument();
    unmount();

    week = () => Response.json(activity('7d', []));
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

  it('says nothing about the week when the week did not load', async () => {
    day = () => Response.json(activity('24h', []));
    week = () => Response.json({ detail: 'no' }, { status: 500 });
    const { user } = render(<StreamsView />);
    const again = await screen.findByRole('button', { name: 'try again' });
    expect(screen.queryByText(/Nothing has moved/)).not.toBeInTheDocument();

    week = () => Response.json(activity('7d', [saved('w1', 60 * HOUR)]));
    await user.click(again);
    expect(await lane('orders')).toBeVisible();
  });

  it('waits for the projects just picked before it calls them quiet', async () => {
    const { rerender } = render(<StreamsView projectIds={['orders']} />);
    await lane('orders');

    let answer: (response: Response) => void = () => undefined;
    day = () =>
      new Promise<Response>(resolve => {
        answer = resolve;
      });
    rerender(<StreamsView projectIds={['billing']} />);
    expect(await screen.findByRole('status', { name: 'Loading' })).toBeVisible();
    expect(screen.queryByText(/Nothing has moved/)).not.toBeInTheDocument();

    answer(Response.json(activity('24h', [saved('b1', HOUR, 'billing')])));
    expect(await lane('billing')).toBeVisible();
    expect(screen.queryByRole('toolbar', { name: /^orders/ })).not.toBeInTheDocument();
  });

  it('keeps every reply in a conversation about the project picked, and no other project', async () => {
    messages = [
      { ...said('m1', 3 * 60_000, 'the launch'), project_id: 'orders' },
      { ...said('m2', 2 * 60_000, 'the launch'), body: 'on it' },
      { ...said('m3', 60_000, 'the invoices'), project_id: 'billing' },
    ];
    const { user } = render(<StreamsView projectIds={['orders']} />);
    await lane('the launch');
    expect(screen.queryByRole('toolbar', { name: /^the invoices/ })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /^the launch/ }));
    const panel = within(screen.getByRole('region', { name: 'the launch' }));
    expect(panel.getByText('about the launch')).toBeVisible();
    expect(panel.getByText('on it')).toBeVisible();
  });

  it('reads on when one page of messages does not reach the start of the day', async () => {
    messages = [
      said('first', 5 * HOUR, 'the launch'),
      ...Array.from({ length: NET_STREAM_LIMIT }, (_, n) =>
        said(`n${n}`, 2 * HOUR - n * 1000, 'the build')
      ),
    ];
    render(<StreamsView />);
    expect(await lane('the build')).toBeVisible();
    expect(await screen.findByText('the launch')).toBeVisible();
  });

  it('does not name a conversation after a reply in it', async () => {
    messages = [said('m1', HOUR, 'gh:acme/shop#61'), said('m2', HOUR, 'gh:acme/shop#62')];
    threads = [
      { channel: '#reviews', thread: 'gh:acme/shop#61', first_message_at: agoIso(90 * HOUR) },
      { channel: '#reviews', thread: 'gh:acme/shop#62', first_message_at: messages[1].created_at },
    ];
    render(<StreamsView />);
    expect(await lane('shop #61')).toBeVisible();
    expect(await lane('about gh:acme/shop#62')).toBeVisible();
  });

  it('says so when the conversations did not load, and never calls that a quiet week', async () => {
    isFeedDown = true;
    const { user, unmount, queryClient } = render(<StreamsView />);
    const orders = await lane('orders');
    expect(screen.getByRole('alert')).toHaveTextContent("The conversations didn't load.");
    // Asking again, which the feed does by itself, leaves the lanes where they are.
    const { fetch } = globalThis;
    let fail: () => void = () => undefined;
    vi.stubGlobal('fetch', (input: string) =>
      input.includes('/net/feed')
        ? new Promise((_resolve, reject) => {
            fail = () => reject(new Error('no'));
          })
        : fetch(input)
    );
    act(() => void queryClient.refetchQueries({ queryKey: ['net', 'feed'] }));
    await waitFor(() => expect(queryClient.isFetching({ queryKey: ['net', 'feed'] })).toBe(1));
    expect(orders).toBeInTheDocument();
    expect(screen.getByRole('alert')).toBeInTheDocument();
    fail();
    await waitFor(() => expect(queryClient.isFetching({ queryKey: ['net', 'feed'] })).toBe(0));
    vi.stubGlobal('fetch', fetch);

    isFeedDown = false;
    messages = [said('m1', HOUR, 'the launch')];
    await user.click(screen.getByRole('button', { name: 'try again' }));
    expect(await lane('the launch')).toBeVisible();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    unmount();

    isFeedDown = true;
    day = () => Response.json(activity('24h', []));
    render(<StreamsView />);
    expect(await screen.findByRole('button', { name: 'try again' })).toBeVisible();
    expect(screen.queryByText(/Nothing has moved/)).not.toBeInTheDocument();
  });

  it('holds the lanes while pointed at, tabbed to, or open', async () => {
    messages = [said('m1', 2 * 60_000, 'one'), said('m2', 60_000, 'two')];
    day = () => Response.json(activity('24h', []));
    const { user, queryClient } = render(<StreamsView />);
    await lane('one');
    const names = () => screen.getAllByRole('toolbar').map(({ ariaLabel }) => ariaLabel?.[0]);
    expect(names().join('')).toBe('to');
    const arrive = async (name: string) => {
      messages = [...messages, said(name, 0, name)];
      await act(() => queryClient.invalidateQueries());
      await lane(name);
      return names().join('');
    };

    const list = screen.getByRole('button', { name: /^two/ });
    await user.hover(list);
    expect(await arrive('alpha')).toBe('toa');
    await user.unhover(list);
    expect(names().join('')).toBe('ato');

    await user.click(screen.getByRole('button', { name: 'connect an agent' }));
    await user.tab();
    expect(await arrive('beta')).toBe('atob');
    await user.tab({ shift: true });
    expect(names().join('')).toBe('bato');

    await user.click(screen.getByRole('button', { name: /^two/ }));
    await user.unhover(list);
    expect(await arrive('gamma')).toBe('batog');
    await user.click(screen.getByRole('button', { name: 'Close' }));
    await user.click(screen.getByRole('heading', { name: "what's going on" }));
    expect(names().join('')).toBe('gbato');
  });

  it('lets go of what is more than a day old, however old the answer is', async () => {
    day = () => Response.json(activity('24h', [saved('friday', 62 * HOUR)]));
    week = () => Response.json(activity('7d', [saved('friday', 62 * HOUR)]));
    render(<StreamsView />);
    expect(await lane('orders')).toBeVisible();
    expect(screen.getByText('a week')).toBeInTheDocument();
  });

  it('opens a project on its page, with nothing to delete it by', async () => {
    day = () =>
      Response.json(
        activity('24h', [
          {
            ...saved('p9', 60_000),
            kind: 'entity',
            entity_type: 'project',
            href: '/projects?id=p9',
          },
        ])
      );
    const { user } = render(<StreamsView />);
    await user.click(within(await lane('orders')).getByRole('button', { name: /^Ada/ }));
    expect(screen.getByRole('link', { name: 'decision p9' })).toHaveAttribute(
      'href',
      '/projects?id=p9'
    );
    expect(screen.queryByRole('button', { name: /fix this memory/ })).not.toBeInTheDocument();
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
    // One that an open menu already answered is not for the panel.
    const menu = document.body.appendChild(document.createElement('div'));
    menu.addEventListener('keydown', event => event.preventDefault());
    fireEvent.keyDown(menu, { key: 'Escape' });
    menu.remove();
    expect(panel).toBeInTheDocument();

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

  it('keeps what is written in the dialog when Escape leaves the field', async () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn((media: string) => ({
        matches: false,
        media,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      }))
    );
    messages = [said('m1', 60_000, 'the launch')];
    const { user } = render(<StreamsView />);
    await lane('the launch');
    await user.click(screen.getByRole('button', { name: /^the launch/ }));
    const field = within(screen.getByRole('dialog')).getByRole('textbox');

    await user.type(field, 'hold on{Escape}');
    expect(field).toHaveValue('hold on');
    expect(field).not.toHaveFocus();
    expect(screen.getByRole('dialog')).toBeVisible();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('lets one more agent in', async () => {
    const { user } = render(<StreamsView />);
    await user.click(screen.getByRole('button', { name: 'connect an agent' }));
    expect(screen.getByTestId('connect-modal')).toBeInTheDocument();
  });
});
