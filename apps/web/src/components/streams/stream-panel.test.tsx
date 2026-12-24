import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { NetMessage } from '@/lib/api/net';
import { render, screen } from '@/test/utils';
import { StreamPanel } from './stream-panel';
import { streamsFrom } from './streams';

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
});
