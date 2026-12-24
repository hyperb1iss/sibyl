import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ProjectSelector } from '@/components/layout/project-selector';
import {
  FIXTURE_PROJECTS,
  fixturePresence,
  fixtureQuietTeam,
  fixtureTeamActivity,
} from '@/components/team/team-activity.fixtures';
import type { TeamActivityResponse } from '@/lib/api/activity';
import type { NetPresenceResponse } from '@/lib/api/net';
import { ProjectContextProvider } from '@/lib/project-context';
import { render, screen, waitFor, within } from '@/test/utils';

// A URL that moves when the page writes to it, like the real router.
const navigation = vi.hoisted(() => {
  let params = new URLSearchParams();
  const listeners = new Set<() => void>();
  return {
    replace: vi.fn(),
    get params() {
      return params;
    },
    set(search: string) {
      params = new URLSearchParams(search);
      for (const listener of listeners) listener();
    },
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
});

vi.mock('next/navigation', async () => {
  const { useSyncExternalStore } = await import('react');
  return {
    useRouter: () => ({ replace: navigation.replace, push: vi.fn() }),
    usePathname: () => '/team',
    useSearchParams: () =>
      useSyncExternalStore(
        navigation.subscribe,
        () => navigation.params,
        () => navigation.params
      ),
  };
});

import { TeamContent } from './team-content';

const NOW = Date.now();

const PROJECTS_RESPONSE = {
  mode: 'list',
  filters: {},
  total: FIXTURE_PROJECTS.length,
  has_more: false,
  entities: FIXTURE_PROJECTS.map(project => ({
    id: project.id,
    type: 'project',
    name: project.name,
    description: '',
    metadata: {},
  })),
};

const ME_RESPONSE = {
  user: {
    id: 'user_grace',
    github_id: null,
    email: 'grace@example.com',
    name: 'Grace Hopper',
    avatar_url: null,
  },
  organization: { id: 'org_1', slug: 'team', name: 'Team' },
  org_role: 'admin',
};

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

let activityResponse: (url: URL) => Response | Promise<Response>;
let fetchMock: ReturnType<typeof vi.fn>;
/** Null when presence cannot be read. */
let presence: NetPresenceResponse | null;

function activityRequests(): URL[] {
  return fetchMock.mock.calls
    .map(([input]) => new URL(String(input), 'http://localhost'))
    .filter(url => url.pathname === '/api/activity/team');
}

function lastActivityRequest(): URL | undefined {
  return activityRequests().at(-1);
}

/** Answer like the API: an actor_id request gets only that member's feed. */
function serve(response: TeamActivityResponse) {
  activityResponse = url => {
    const actor = url.searchParams.get('actor_id');
    if (!actor) return json(response);
    return json({
      ...response,
      actor_id: actor,
      recent: response.recent.filter(item => item.actor_id === actor),
    });
  };
}

function renderTeam(search = 'projects=all') {
  navigation.set(search);
  return render(
    <ProjectContextProvider>
      {/* The header's picker, which is how a person changes the page's scope. */}
      <ProjectSelector />
      <TeamContent />
    </ProjectContextProvider>
  );
}

// jsdom in this runner has no usable localStorage, and the project context
// remembers "All projects" there, so each test gets its own empty store.
function createMemoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    get length() {
      return store.size;
    },
    clear: () => store.clear(),
    getItem: (key: string) => store.get(key) ?? null,
    key: (index: number) => [...store.keys()][index] ?? null,
    removeItem: (key: string) => {
      store.delete(key);
    },
    setItem: (key: string, value: string) => {
      store.set(key, String(value));
    },
  };
}

function feed() {
  return screen.getByRole('region', { name: /^what .* been doing$/ });
}

const PEOPLE = { name: 'people' };

describe('TeamContent', () => {
  beforeEach(() => {
    navigation.replace.mockReset();
    navigation.replace.mockImplementation((href: string) => {
      navigation.set(href.split('?')[1] ?? '');
    });
    serve(fixtureTeamActivity(NOW));
    presence = null;
    fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost');
      if (url.pathname === '/api/activity/team') return activityResponse(url);
      if (url.pathname === '/api/search/explore') return json(PROJECTS_RESPONSE);
      if (url.pathname === '/api/auth/me') return json(ME_RESPONSE);
      if (url.pathname === '/api/net/presence' && presence) return json(presence);
      return json({ detail: 'not found' }, 404);
    });
    vi.stubGlobal('fetch', fetchMock);
    vi.stubGlobal('localStorage', createMemoryStorage());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('leads with whoever has been around, and keeps quiet members on the page', async () => {
    renderTeam();

    const people = await screen.findByRole('region', PEOPLE);
    const names = within(people)
      .getAllByRole('button')
      .map(button => button.textContent);
    expect(names).toEqual([
      'Ada Lovelace',
      'Grace Hopper',
      'Alan Turing',
      'Katherine Johnson',
      expect.stringContaining('Margaret Hamilton'),
      expect.stringContaining('Dennis Ritchie'),
    ]);

    expect(within(people).getByRole('heading', { name: 'quiet in the last 7 days' })).toBeVisible();
    const quiet = within(people).getByRole('button', { name: /Margaret Hamilton/ });
    expect(quiet.closest('article')).toBeNull();

    const ada = within(people).getByRole('button', { name: 'Ada Lovelace' }).closest('article');
    const did = within(ada as HTMLElement).getByRole('list', { name: 'What Ada Lovelace did' });
    expect(
      within(did)
        .getAllByRole('listitem')
        .map(item => item.textContent)
    ).toEqual(['5 tasks done', '3 tasks opened', '12 captures', '4 notes', '5 more']);

    await waitFor(() =>
      expect(
        within(people).getByRole('button', { name: 'Grace Hopper' }).closest('article')
      ).toHaveTextContent('you, admin')
    );
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('four people at work.');
    expect(screen.getByRole('list', { name: 'Done in the last 7 days' })).toHaveTextContent(
      '10 tasks done'
    );
  });

  it('defaults to seven days and refetches when the window changes', async () => {
    const { user } = renderTeam();
    await screen.findByRole('region', PEOPLE);

    expect(lastActivityRequest()?.searchParams.get('window')).toBe('7d');
    expect(screen.getByRole('button', { name: '7 days' })).toHaveAttribute('aria-pressed', 'true');

    await user.click(screen.getByRole('button', { name: '24 hours' }));

    const href = navigation.replace.mock.calls.at(-1)?.[0] as string;
    const url = new URL(href, 'http://localhost');
    expect(url.pathname).toBe('/team');
    expect(url.searchParams.get('window')).toBe('24h');
    expect(url.searchParams.get('projects')).toBe('all');
    await waitFor(() => expect(lastActivityRequest()?.searchParams.get('window')).toBe('24h'));
    expect(screen.getByRole('button', { name: '24 hours' })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
  });

  it('keeps the current answer on screen while a new window loads', async () => {
    const { user } = renderTeam();
    await screen.findByRole('region', PEOPLE);

    // The 24h answer never arrives, so the page stays mid-switch.
    activityResponse = url =>
      url.searchParams.get('window') === '24h'
        ? new Promise<Response>(() => undefined)
        : json(fixtureTeamActivity(NOW));
    await user.click(screen.getByRole('button', { name: '24 hours' }));

    await waitFor(() => expect(lastActivityRequest()?.searchParams.get('window')).toBe('24h'));
    const people = screen.getByRole('region', PEOPLE);
    expect(people).toHaveAttribute('aria-busy', 'true');
    expect(screen.queryByLabelText('Loading team activity')).not.toBeInTheDocument();
    // The summary still describes the data on screen, not the pending window.
    expect(screen.getByRole('list', { name: 'Done in the last 7 days' })).toBeVisible();
  });

  it('opens a first visit on one project and never asks for every project', async () => {
    renderTeam('');

    await screen.findByRole('region', PEOPLE);
    expect(activityRequests().map(url => url.searchParams.get('project_id'))).toEqual([
      'project_core',
    ]);
  });

  it('scopes a shared project link without an unscoped request first', async () => {
    renderTeam('projects=project_web');

    await screen.findByRole('region', PEOPLE);
    expect(activityRequests().map(url => url.searchParams.get('project_id'))).toEqual([
      'project_web',
    ]);
  });

  it('does not count somebody listening as at work in the picked project', async () => {
    presence = fixturePresence(NOW);
    serve({ ...fixtureQuietTeam(NOW), project_id: 'project_web', project_ids: ['project_web'] });
    renderTeam('projects=project_web');

    const people = await screen.findByRole('region', PEOPLE);
    const ada = within(people).getByRole('button', { name: 'Ada Lovelace' }).closest('li');
    await waitFor(() => expect(ada).toHaveTextContent('listening now'));
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('all quiet.');
  });

  it('reads the window from a shared link', async () => {
    renderTeam('projects=all&window=30d');

    await screen.findByRole('region', PEOPLE);
    expect(activityRequests().map(url => url.searchParams.get('window'))).toEqual(['30d']);
  });

  it('scopes the request to the project picked in the header', async () => {
    const { user } = renderTeam();
    await screen.findByRole('region', PEOPLE);
    expect(lastActivityRequest()?.searchParams.has('project_id')).toBe(false);

    await user.click(screen.getByRole('button', { name: /All projects/ }));
    await user.click(await screen.findByRole('button', { name: 'Sibyl Web' }));

    await waitFor(() =>
      expect(lastActivityRequest()?.searchParams.get('project_id')).toBe('project_web')
    );
    const href = navigation.replace.mock.calls.at(-1)?.[0] as string;
    expect(new URL(href, 'http://localhost').searchParams.get('projects')).toBe('project_web');

    await user.click(screen.getByRole('button', { name: /^Sibyl Web/, expanded: false }));
    await user.click(screen.getByRole('button', { name: 'All projects' }));

    await waitFor(() => expect(lastActivityRequest()?.searchParams.has('project_id')).toBe(false));
  });

  it('narrows the feed to one person on the server and back', async () => {
    const { user } = renderTeam();
    await screen.findByRole('region', PEOPLE);
    expect(within(feed()).getAllByRole('link')).toHaveLength(14);

    const alan = screen.getByRole('button', { name: 'Alan Turing' });
    await user.click(alan);

    expect(alan).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() =>
      expect(lastActivityRequest()?.searchParams.get('actor_id')).toBe('user_alan')
    );
    expect(lastActivityRequest()?.searchParams.get('window')).toBe('7d');
    await waitFor(() => expect(feed().parentElement).not.toHaveAttribute('aria-busy'));
    expect(
      within(feed())
        .getAllByRole('link')
        .map(link => link.textContent)
    ).toEqual([
      'Reranker weights drift after a passage rebuild',
      'Context packs lose agent diaries without a null project',
    ]);

    await user.click(alan);
    expect(alan).toHaveAttribute('aria-pressed', 'false');
    await waitFor(() => expect(within(feed()).getAllByRole('link')).toHaveLength(14));
    expect(lastActivityRequest()?.searchParams.has('actor_id')).toBe(false);
  });

  it('narrows the feed at once while the person request loads', async () => {
    const { user } = renderTeam();
    await screen.findByRole('region', PEOPLE);

    // The member's answer never arrives: the page must not wait on it.
    activityResponse = url =>
      url.searchParams.has('actor_id')
        ? new Promise<Response>(() => undefined)
        : json(fixtureTeamActivity(NOW));
    await user.click(screen.getByRole('button', { name: 'Alan Turing' }));

    expect(within(feed()).getAllByRole('link')).toHaveLength(2);
    await waitFor(() =>
      expect(lastActivityRequest()?.searchParams.get('actor_id')).toBe('user_alan')
    );
    // Only the feed is waiting; the people grid is current.
    expect(feed().parentElement).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByRole('region', PEOPLE)).not.toHaveAttribute('aria-busy');
  });

  it('tells a person filter with nothing to show apart from an empty team', async () => {
    const { user } = renderTeam();
    await screen.findByRole('region', PEOPLE);

    await user.click(screen.getByRole('button', { name: /Margaret Hamilton/ }));

    expect(
      within(feed()).getByText('nothing from Margaret Hamilton in the last 7 days.')
    ).toBeVisible();
    await user.click(within(feed()).getByRole('button', { name: 'show everyone' }));
    expect(within(feed()).getAllByRole('link')).toHaveLength(14);
  });

  it('offers a way back to everyone when a member request fails', async () => {
    const { user } = renderTeam();
    await screen.findByRole('region', PEOPLE);

    activityResponse = url =>
      url.searchParams.has('actor_id')
        ? json({ detail: 'boom' }, 500)
        : json(fixtureTeamActivity(NOW));
    await user.click(screen.getByRole('button', { name: 'Alan Turing' }));

    expect(await screen.findByText("your team didn't load.")).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'show everyone' }));

    expect(await screen.findByRole('region', PEOPLE)).toBeVisible();
    expect(within(feed()).getAllByRole('link')).toHaveLength(14);
    expect(lastActivityRequest()?.searchParams.has('actor_id')).toBe(false);
  });

  it('never shows a member answer as the team feed while deselecting', async () => {
    const { user } = renderTeam();
    await screen.findByRole('region', PEOPLE);
    const alan = screen.getByRole('button', { name: 'Alan Turing' });
    await user.click(alan);
    await user.click(screen.getByRole('button', { name: '30 days' }));
    await waitFor(() => expect(lastActivityRequest()?.searchParams.get('window')).toBe('30d'));
    await waitFor(() => expect(within(feed()).getAllByRole('link')).toHaveLength(2));

    // The team's 30-day answer is not cached yet and never arrives.
    activityResponse = url =>
      url.searchParams.has('actor_id')
        ? json(fixtureTeamActivity(NOW, '30d'))
        : new Promise<Response>(() => undefined);
    await user.click(alan);

    expect(screen.getByLabelText('Loading the team feed')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: /been doing$/ })).not.toBeInTheDocument();
  });

  it('names actors and projects from the item, with fallbacks', async () => {
    const base = fixtureTeamActivity(NOW);
    const [first, second, third] = base.recent;
    serve({
      ...base,
      recent: [
        // Not in the people list, but the item carries its own names.
        {
          ...first,
          actor_id: 'user_former',
          actor_name: 'Former Teammate',
          actor_avatar_url: null,
          project_id: 'project_gone',
          project_name: 'Retired Project',
        },
        // No names on the item: fall back to the people list and project lookup.
        { ...second, actor_name: null, project_name: null },
        // Nothing anywhere names this actor.
        { ...third, actor_id: 'user_ghost', actor_name: null },
      ],
    });
    renderTeam();
    await screen.findByRole('region', PEOPLE);

    const rows = within(feed()).getAllByRole('listitem');
    expect(within(rows[0]).getByText('Former Teammate')).toBeVisible();
    expect(within(rows[0]).getByText('Retired Project')).toBeVisible();
    expect(within(rows[1]).getByText('Grace Hopper')).toBeVisible();
    expect(within(rows[1]).getByText('Sibyl Web')).toBeVisible();
    expect(within(rows[2]).getByText('Someone who left')).toBeVisible();
    expect(within(feed()).getAllByText('Someone who left')).toHaveLength(1);
  });

  it('says who can only read', async () => {
    renderTeam();
    const people = await screen.findByRole('region', PEOPLE);

    const name = within(people).getByRole('button', { name: /Dennis Ritchie/ });
    expect(name.closest('li')).toHaveTextContent('can only read');
  });

  it('labels a bot in the people grid and on its own updates', async () => {
    const base = fixtureTeamActivity(NOW);
    const [first, second] = base.recent;
    serve({
      ...base,
      people: [
        ...base.people,
        {
          ...base.people[2],
          user_id: 'bot_oncall',
          name: 'oncall',
          email: null,
          role: 'member',
          kind: 'service',
          sponsor_user_id: base.people[2].user_id,
        },
      ],
      recent: [
        { ...first, actor_id: 'bot_oncall', actor_name: 'oncall', actor_kind: 'service' },
        second,
      ],
    });
    renderTeam();
    const people = await screen.findByRole('region', PEOPLE);

    const bot = within(people).getByRole('button', { name: 'oncall' }).closest('article');
    expect(bot).toHaveTextContent("Alan Turing's bot");
    const alan = within(people).getByRole('button', { name: 'Alan Turing' }).closest('article');
    expect(alan).not.toHaveTextContent(/\bbot\b/);

    const rows = within(feed()).getAllByRole('listitem');
    expect(rows[0]).toHaveTextContent('oncall (bot)');
    expect(rows[1]).not.toHaveTextContent(/\bbot\b/);
  });

  it('folds a burst of one kind into a row that opens to each item', async () => {
    const base = fixtureTeamActivity(NOW);
    const [first] = base.recent;
    serve({
      ...base,
      recent: ['Ship it', 'Charge late', 'Sign in first'].map((title, index) => ({
        ...first,
        id: `burst_${index}`,
        kind: 'decision',
        entity_type: 'decision',
        title,
        href: `/entities/burst_${index}`,
      })),
    });
    const { user } = renderTeam();
    await screen.findByRole('region', PEOPLE);

    const fold = within(feed()).getByRole('button', { name: /Ada Lovelace saved three decisions/ });
    expect(fold).toHaveAttribute('aria-expanded', 'false');
    expect(within(feed()).queryByRole('link')).toBeNull();
    await user.click(fold);
    expect(fold).toHaveAttribute('aria-expanded', 'true');
    expect(within(feed()).getByRole('link', { name: 'Charge late' })).toHaveAttribute(
      'href',
      '/entities/burst_1'
    );
  });

  it('puts agents beside their people, and is whole when nobody can say who is listening', async () => {
    renderTeam();
    const people = await screen.findByRole('region', PEOPLE);
    expect(within(people).queryByText(/listening/)).toBeNull();
  });

  it('shows who is listening right now, first', async () => {
    presence = fixturePresence(NOW);
    presence.watching[0] = { ...presence.watching[0], user_id: 'user_katherine', agent: 'Codex' };
    renderTeam();
    const people = await screen.findByRole('region', PEOPLE);

    await waitFor(() =>
      expect(within(people).getAllByRole('article')[0]).toHaveTextContent(
        'with Codex, listening now'
      )
    );
    expect(within(people).getAllByRole('button')[0]).toHaveTextContent('Katherine Johnson');
    expect(screen.getByText('1 listening now')).toBeVisible();
  });

  it('asks for several selected projects in one request', async () => {
    renderTeam('projects=project_web,project_core');

    await screen.findByRole('region', PEOPLE);
    const requests = activityRequests();
    expect(requests).toHaveLength(1);
    expect(requests[0].searchParams.getAll('project_id')).toEqual(['project_core', 'project_web']);
  });

  it('says when the feed is cut at the latest 100', async () => {
    serve(fixtureTeamActivity(NOW, '7d', { truncated: true }));
    renderTeam();

    expect(await screen.findByText(/That's the latest 100\./)).toBeVisible();
  });

  it('leaves the truncation note off a complete feed', async () => {
    renderTeam();
    await screen.findByRole('region', PEOPLE);

    expect(screen.queryByText(/the latest 100/)).not.toBeInTheDocument();
  });

  it('shows the empty state when nobody did anything', async () => {
    serve(fixtureQuietTeam(NOW));
    renderTeam();

    expect(await screen.findByText('nothing in the last 7 days.')).toBeVisible();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('all quiet.');
    // The team is still listed, everyone among the quiet.
    const people = screen.getByRole('region', PEOPLE);
    expect(within(people).queryByRole('article')).toBeNull();
    expect(within(people).getAllByRole('button')).toHaveLength(6);
  });

  it('explains a project the viewer cannot read instead of blaming the service', async () => {
    activityResponse = url =>
      url.searchParams.has('project_id')
        ? json({ detail: 'project_scope_denied' }, 403)
        : json(fixtureTeamActivity(NOW));
    const { user } = renderTeam(`projects=${FIXTURE_PROJECTS[0].id}`);

    expect(await screen.findByText("you can't see one of these projects.")).toBeVisible();
    expect(screen.queryByText(/didn't answer/)).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'show every project' }));

    expect(await screen.findByRole('region', PEOPLE)).toBeVisible();
    expect(lastActivityRequest()?.searchParams.has('project_id')).toBe(false);
  });

  it('shows an error with a retry that recovers', async () => {
    activityResponse = () => json({ detail: 'boom' }, 500);
    const { user } = renderTeam();

    expect(await screen.findByText("your team didn't load.")).toBeVisible();

    serve(fixtureTeamActivity(NOW));
    await user.click(screen.getByRole('button', { name: 'try again' }));

    expect(await screen.findByRole('region', PEOPLE)).toBeVisible();
    expect(screen.queryByText("your team didn't load.")).not.toBeInTheDocument();
  });
});
