import { waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { TeamActivityItem } from '@/lib/api/activity';
import type { NetMessage } from '@/lib/api/net';
import { render, screen } from '@/test/utils';
import { HappeningPanel, StreamPanel } from './stream-panel';
import { type Happening, streamsFrom } from './streams';

const BODY = 'do the same for the orders list';

function message(id: string, body: string, name: string): NetMessage {
  return {
    id,
    channel: '#reviews',
    thread: 'gh:acme/shop#61',
    kind: 'message',
    body,
    project_id: null,
    author: { user_id: name, name, email: null, agent: null, session: null },
    api_key_id: null,
    decision_memory_id: null,
    created_at: new Date().toISOString(),
    cursor: id,
  };
}

const streamOf = (...messages: NetMessage[]) => streamsFrom([], messages, new Map())[0];

afterEach(() => vi.unstubAllGlobals());

describe('StreamPanel', () => {
  it('shows what you said at once, and once only when the feed brings it', async () => {
    const opening = message('m1', 'the rounding fix is ready', 'Grace');
    const mine = message('m2', BODY, 'Ada');
    const fetched = vi.fn(async (_url: string, _init?: RequestInit) =>
      Response.json({ message: mine, decision_memory_id: null }, { status: 201 })
    );
    vi.stubGlobal('fetch', fetched);
    const user = userEvent.setup();
    const props = { onPick: vi.fn(), onClose: vi.fn() };
    const { rerender } = render(<StreamPanel stream={streamOf(opening)} {...props} />);

    await user.type(screen.getByRole('textbox'), BODY);
    await user.click(screen.getByRole('button', { name: 'say it' }));

    expect(await screen.findByText(BODY, { selector: 'li *' })).toBeInTheDocument();
    expect(screen.getByRole('textbox')).toHaveValue('');
    const [url, init] = fetched.mock.calls[0];
    expect(url).toContain('/net/messages');
    expect(JSON.parse(String(init?.body))).toEqual({
      channel: '#reviews',
      thread: 'gh:acme/shop#61',
      body: BODY,
    });

    rerender(<StreamPanel stream={streamOf(opening, mine)} {...props} />);
    expect(screen.getAllByText(BODY, { selector: 'li *' })).toHaveLength(1);
  });

  it('sends once, however often the keys are pressed', async () => {
    let answer: (response: Response) => void = () => undefined;
    const fetched = vi.fn(
      () =>
        new Promise<Response>(resolve => {
          answer = resolve;
        })
    );
    vi.stubGlobal('fetch', fetched);
    const { user } = render(
      <StreamPanel
        stream={streamOf(message('m1', 'hello', 'Grace'))}
        onPick={vi.fn()}
        onClose={vi.fn()}
      />
    );
    const field = screen.getByRole('textbox');
    await user.type(field, BODY);
    await user.keyboard('{Meta>}{Enter}{Enter}{/Meta}');
    expect(fetched).toHaveBeenCalledTimes(1);

    // What is written while it goes out stays there.
    await user.type(field, ' too');
    answer(Response.json({ message: message('m2', BODY, 'Ada') }, { status: 201 }));
    expect(await screen.findByText(BODY, { selector: 'li *' })).toBeInTheDocument();
    expect(field).toHaveValue(`${BODY} too`);
  });

  it('says why something was refused, and keeps the words', async () => {
    const reason = "ada is a member's handle, and their inbox is @ada";
    const fetched = vi.fn(async () =>
      Response.json({ error: 'inbox_without_at', message: reason }, { status: 422 })
    );
    vi.stubGlobal('fetch', fetched);
    const { user } = render(
      <StreamPanel
        stream={streamOf(message('m1', 'hello', 'Grace'))}
        onPick={vi.fn()}
        onClose={vi.fn()}
      />
    );

    await user.type(screen.getByRole('textbox'), BODY);
    await user.click(screen.getByRole('button', { name: 'say it' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      `That didn't go through. ${reason}.`
    );
    expect(screen.getByRole('textbox')).toHaveValue(BODY);
  });

  it('links a project to its page, and marks the one that was picked', () => {
    const stream = streamsFrom(
      [item('project', 'p9', '/projects?id=p9'), item('decision', 'd1', '/entities/d1')],
      [],
      new Map()
    )[0];
    render(<StreamPanel stream={stream} pickedId="entity:p9" onPick={vi.fn()} onClose={vi.fn()} />);
    const link = screen.getByRole('link', { name: 'title of p9' });
    expect(link).toHaveAttribute('href', '/projects?id=p9');
    expect(link.closest('li')).toHaveAttribute('aria-current', 'true');
    expect(screen.getByRole('button', { name: 'title of d1' }).closest('li')).not.toHaveAttribute(
      'aria-current'
    );
  });
});

const NOW = new Date().toISOString();

function item(type: string, id: string, href: string): TeamActivityItem {
  return {
    kind: type === 'decision' ? 'decision' : 'entity',
    id,
    title: `title of ${id}`,
    entity_type: type,
    project_id: 'p1',
    project_name: 'Orders',
    actor_id: 'ada',
    actor_name: 'Ada',
    actor_avatar_url: null,
    actor_kind: 'user',
    at: NOW,
    href,
  };
}

describe('HappeningPanel', () => {
  const stream = streamsFrom([item('decision', 'x1', '/entities/x1')], [], new Map())[0];

  function open(kind: 'task' | 'memory' | 'note', onClose = vi.fn(), within = stream) {
    const happening = {
      ...within.happenings[0],
      opens: { kind, id: 'x1', href: '/x1' },
    } as Happening & { opens: NonNullable<Happening['opens']> };
    return render(<HappeningPanel happening={happening} stream={within} onClose={onClose} />);
  }

  const entity = (over: object = {}) => ({
    id: 'x1',
    name: 'Batch the queue',
    entity_type: 'decision',
    description: '',
    content: 'two phases',
    metadata: { project_id: 'p1' },
    related: [],
    created_at: NOW,
    updated_at: NOW,
    ...over,
  });

  it('opens a memory in its project, and closes once it is deleted', async () => {
    const fetched = vi.fn(async (_url: string, init?: RequestInit) =>
      init?.method === 'DELETE' ? new Response(null, { status: 204 }) : Response.json(entity())
    );
    vi.stubGlobal('fetch', fetched);
    const onClose = vi.fn();
    const { user } = open('memory', onClose);

    expect(await screen.findByRole('link', { name: 'Orders' })).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'fix this memory' }));
    await user.click(screen.getByRole('button', { name: 'delete this memory' }));
    expect(onClose).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('does not take the name of a conversation for a project', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => Response.json(entity()))
    );
    const conversation = streamOf({ ...message('m1', 'hello', 'Ada'), thread: 'the launch' });
    open('memory', vi.fn(), conversation);
    expect(await screen.findByRole('button', { name: 'fix this memory' })).toBeVisible();
    expect(screen.queryByRole('link', { name: 'the launch' })).not.toBeInTheDocument();
  });

  it('asks for a note where notes are kept', async () => {
    const asked: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        asked.push(url);
        return url.includes('/entities/captures/')
          ? Response.json({
              id: 'x1',
              title: 'Two phases',
              raw_content: 'reserve, then settle',
              entity_type: 'raw_memory',
              entity_id: null,
              memory_scope: 'project',
              project_id: 'p1',
              review_state: 'pending',
              capture_surface: 'cli',
              tags: [],
              metadata: {},
              created_at: NOW,
              created_by_user_id: 'ada',
              content_redacted: false,
            })
          : Response.json({ detail: 'not here' }, { status: 404 });
      })
    );
    open('note');
    expect(await screen.findByText('reserve, then settle')).toBeVisible();
    expect(asked.some(url => /\/entities\/x1/.test(url))).toBe(false);
  });

  it('shows what was decided when the note behind it is somebody else’s', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => Response.json({ error: 'not_found' }, { status: 404 }))
    );
    open('note');
    expect(await screen.findByText('title of x1')).toBeVisible();
    expect(screen.getByText(/The note behind this is private to/)).toHaveTextContent('Ada');
  });

  it('tells a memory that is gone from one that did not load', async () => {
    let answer = () => Response.json({ detail: 'no' }, { status: 500 });
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => answer())
    );
    const { user } = open('memory');
    expect(await screen.findByText(/That memory didn't load/)).toBeVisible();
    answer = () => Response.json({ error: 'not_found' }, { status: 404 });
    await user.click(screen.getByRole('button', { name: 'try again' }));
    expect(await screen.findByText("That memory isn't here any more.")).toBeVisible();
  });

  it('shows where a task stands: what you pick, and what others make of it later', async () => {
    let status = 'todo';
    let isRefused = true;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method === 'PATCH') {
          if (isRefused) return Response.json({ detail: 'no' }, { status: 500 });
          status = JSON.parse(String(init.body)).metadata.status;
        }
        return Response.json(entity({ entity_type: 'task', metadata: { status } }));
      })
    );
    const { user, queryClient } = open('task');
    const picked = () => screen.getByRole('button', { pressed: true });
    await waitFor(() => expect(picked()).toHaveTextContent('todo'));
    const doing = screen.getByRole('button', { name: /doing/ });

    await user.click(doing);
    expect(await screen.findByText(/That didn't change/)).toBeVisible();
    expect(picked()).toHaveTextContent('todo');

    isRefused = false;
    await user.click(doing);
    await waitFor(() => expect(picked()).toHaveTextContent('doing'));

    status = 'done';
    await queryClient.invalidateQueries();
    await waitFor(() => expect(picked()).toHaveTextContent('done'));
  });
});
