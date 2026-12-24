import { keepPreviousData } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ContinuityBrief } from '@/lib/api/continuity';
import { createTestQueryClient, render, screen, within } from '@/test/utils';
import { ContinuityContent } from './continuity-content';

const navigation = vi.hoisted(() => ({ params: new URLSearchParams(), push: vi.fn() }));
vi.mock('next/navigation', () => ({
  useRouter: () => navigation,
  useSearchParams: () => navigation.params,
}));

const source = 'https://chat.example/threads/18?a=1&b=2#last';
const evidence = 'http://127.0.0.1:3337/a/report/1';
const brief: ContinuityBrief = {
  project_id: 'relay',
  subject: 'Studio/relay#42',
  revision: 'headC',
  sources: [source],
  reasons: [
    {
      reason_id: 'review',
      why: 'Duplicate delivery',
      until: 'Review confirmed',
      beneficiary: 'Reviewer',
      evidence_url: evidence,
      settled_revision: 'headB',
    },
    {
      reason_id: 'release',
      why: 'Check the rollout',
      until: 'Deployed to staging',
      beneficiary: 'Operations',
      evidence_url: null,
      settled_revision: null,
    },
  ],
};

let projects: { id: string; name: string }[];
let respond: (url: URL) => Response | Promise<Response>;
let reads: URL[];
const renderPage = (params: Record<string, string> = {}) => {
  navigation.params = new URLSearchParams(params);
  return render(<ContinuityContent />);
};

describe('ContinuityContent', () => {
  beforeEach(() => {
    navigation.push.mockReset();
    projects = [{ id: 'relay', name: 'Relay' }];
    reads = [];
    respond = () => Response.json({ subjects: [brief] });
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://localhost');
      if (url.pathname === '/api/search/explore') {
        return Response.json({ entities: projects, has_more: false });
      }
      expect(init?.method ?? 'GET').toBe('GET');
      reads.push(url);
      return respond(url);
    });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('opens on what is still open, from old and new links alike', async () => {
    renderPage();
    expect(screen.getByLabelText('Loading open work')).toHaveAttribute('aria-busy', 'true');
    expect(await screen.findByRole('region', { name: 'Still open' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('one thing still open.');
    expect(screen.getByRole('link', { name: 'still open' })).toHaveAttribute(
      'aria-current',
      'page'
    );
    expect(screen.getByRole('link', { name: 'everything' })).toHaveAttribute(
      'href',
      '/net/continuity?project_id=relay&view=subjects'
    );
  });

  it('keeps open reasons first and ties evidence to the revision that settled its reason', async () => {
    renderPage({ view: 'subjects' });
    const card = await screen.findByRole('article', { name: brief.subject });
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      'one thing open, one settled.'
    );
    expect(reads.map(url => url.pathname + url.search)).toEqual([
      '/api/continuity/subjects?project_id=relay',
    ]);
    expect(within(card).getByText('headC')).toBeInTheDocument();
    expect(within(card).getByRole('link', { name: brief.subject })).toHaveAttribute(
      'href',
      '/net/continuity?project_id=relay&subject=Studio%2Frelay%2342&view=subjects'
    );
    expect(within(card).getByRole('link', { name: /chat.example/ })).toHaveAttribute(
      'href',
      source
    );
    const reasons = within(card).getByRole('list', { name: 'Reasons' });
    const [release, review] = within(reasons).getAllByRole('listitem');
    expect(within(release).getByRole('heading', { name: 'Check the rollout' })).toBeInTheDocument();
    expect(within(release).getByRole('img', { name: 'open' })).toBeInTheDocument();
    expect(release).toHaveTextContent('for Operations');
    expect(release).toHaveTextContent('until Deployed to staging');
    expect(within(release).queryByRole('link')).toBeNull();
    expect(within(review).getByRole('heading', { name: 'Duplicate delivery' })).toBeInTheDocument();
    // Settled at headB, and the subject has moved on to headC since.
    expect(within(review).getByRole('img', { name: 'settled' })).toBeInTheDocument();
    expect(review).toHaveTextContent('settled on an earlier version, so check it again');
    expect(within(review).getByText('headB')).toBeInTheDocument();
    expect(within(review).getByRole('link', { name: 'see the proof' })).toHaveAttribute(
      'href',
      evidence
    );
  });

  it.each(['subjects', 'brief', 'fleet'])(
    'hides the prior project while the next %s request is pending',
    async view => {
      projects.push({ id: 'other', name: 'Other' });
      const queryClient = createTestQueryClient();
      queryClient.setDefaultOptions({ queries: { placeholderData: keepPreviousData } });
      navigation.params = new URLSearchParams({ project_id: 'relay', view });
      if (view === 'brief') navigation.params.set('subject', brief.subject);
      respond = () => Response.json(view === 'brief' ? brief : { subjects: [brief] });
      const { rerender } = render(<ContinuityContent />, { queryClient });
      await screen.findByText('headC');

      const pending = Promise.withResolvers<Response>();
      respond = () => pending.promise;
      navigation.params.set('project_id', 'other');
      rerender(<ContinuityContent />);
      expect(reads.at(-1)?.searchParams.get('project_id')).toBe('other');
      expect(screen.queryByText('headC')).toBeNull();
      expect(screen.getByLabelText('Loading open work')).toBeInTheDocument();
      const next = { ...brief, project_id: 'other', revision: 'headD' };
      pending.resolve(Response.json(view === 'brief' ? next : { subjects: [next] }));
      await screen.findByText('headD');
    }
  );

  it('keeps sources and exact evidence with each open reason after filtering', async () => {
    const extra = { ...brief.reasons[1], beneficiary: 'QA', reason_id: 'verify' };
    respond = () => Response.json({ subjects: [{ ...brief, reasons: [...brief.reasons, extra] }] });
    const { user } = renderPage({ view: 'fleet' });
    const fleet = await screen.findByRole('region', { name: 'Still open' });
    expect(within(fleet).getByRole('status')).toHaveTextContent('two things shown');
    await user.selectOptions(screen.getByRole('combobox', { name: 'Who is waiting' }), 'QA');
    expect(within(fleet).getByRole('status')).toHaveTextContent('one thing shown');
    expect(fleet.querySelectorAll(`a[href="${source}"]`)).toHaveLength(1);
    expect(fleet.querySelectorAll(`a[href="${evidence}"]`)).toHaveLength(1);
    await user.click(within(fleet).getByText('details'));
    expect(fleet).toHaveTextContent('review at headB');
    expect(within(fleet).getByRole('link', { name: 'see the proof' })).toHaveAttribute(
      'href',
      evidence
    );
  });

  it('groups the entire fleet, then filters without losing sibling obligations', async () => {
    const open = { ...brief.reasons[1], created_by: 'recorder' };
    const historical = { ...brief.reasons[0], settled_by: 'verifier' };
    const second = {
      ...brief,
      subject: 'Studio/relay#43',
      reasons: [open, { ...open, beneficiary: 'Reviewer', reason_id: 'review' }],
    };
    respond = url =>
      Response.json(
        url.searchParams.has('after')
          ? { subjects: [second] }
          : { subjects: [{ ...brief, reasons: [historical, open] }], next_after: brief.subject }
      );
    const { user } = renderPage({ project_id: 'relay', view: 'fleet', source_url: source });
    const fleet = await screen.findByRole('region', { name: 'Still open' });
    expect(reads.map(url => Object.fromEntries(url.searchParams))).toEqual([
      { project_id: 'relay', source_url: source },
      { project_id: 'relay', source_url: source, after: brief.subject },
    ]);
    expect(screen.getByText(/Who's working on it isn't recorded/)).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('three things still open.');
    expect(within(fleet).getByRole('status')).toHaveTextContent('three things shown');
    const operations = within(fleet).getByRole('region', { name: 'For Operations' });
    expect(within(operations).getAllByRole('listitem')).toHaveLength(2);
    const [row] = within(operations).getAllByRole('listitem');
    expect(within(row).getByRole('link', { name: brief.subject })).toHaveAttribute(
      'href',
      `/net/continuity?project_id=relay&subject=Studio%2Frelay%2342&source_url=${encodeURIComponent(source)}`
    );
    await user.click(within(row).getByText('details'));
    expect(row).toHaveTextContent('noted byrecorder');
    expect(row).toHaveTextContent('review at headB settled by verifier');
    expect(within(row).getByRole('link', { name: 'see the proof' })).toHaveAttribute(
      'href',
      evidence
    );
    expect(within(row).getByRole('link', { name: /chat.example/ })).toHaveAttribute('href', source);
    await user.selectOptions(
      screen.getByRole('combobox', { name: 'Who is waiting' }),
      'Operations'
    );
    await user.click(screen.getByRole('checkbox', { name: 'open for more than one reason' }));
    expect(within(fleet).getByRole('status')).toHaveTextContent('one thing shown');
    expect(within(fleet).getByRole('listitem')).toHaveTextContent(second.subject);
    expect(within(fleet).getByRole('listitem')).toHaveTextContent('one of two open reasons');
    await user.type(screen.getByRole('searchbox'), '#42');
    expect(screen.getByText('nothing matches.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'show all of it' }));
    expect(within(fleet).getAllByRole('listitem')).toHaveLength(3);
    expect(reads).toHaveLength(2);
  });

  it('withholds fleet totals on a later failure and retries from the beginning', async () => {
    respond = () => {
      if (reads.length === 1) return Response.json({ subjects: [brief], next_after: 'more' });
      if (reads.length === 2) return Response.json({}, { status: 503 });
      return Response.json({ subjects: [{ ...brief, reasons: [brief.reasons[0]] }] });
    };
    const { user } = renderPage({ view: 'fleet' });
    await screen.findByText("open work didn't load.");
    expect(screen.queryByText(brief.subject)).toBeNull();
    await user.click(screen.getByRole('button', { name: 'try again' }));
    await screen.findByText('nobody is waiting here.');
    expect(reads.map(url => url.searchParams.get('after'))).toEqual([null, 'more', null]);
  });

  it('stops on a repeated fleet cursor', async () => {
    respond = () => Response.json({ subjects: [brief], next_after: brief.subject });
    renderPage({ view: 'fleet' });
    await screen.findByText("open work didn't load.");
    expect(reads).toHaveLength(2);
  });

  it('reads an exact subject independently of the list and keeps the way back', async () => {
    respond = () => Response.json(brief);
    renderPage({ project_id: 'relay', subject: brief.subject, source_url: source });
    await screen.findByRole('article');
    expect(reads.map(url => url.pathname + url.search)).toEqual([
      '/api/continuity/brief?project_id=relay&subject=Studio%2Frelay%2342',
    ]);
    expect(screen.getByRole('link', { name: "what's still open from this link" })).toHaveAttribute(
      'href',
      `/net/continuity?project_id=relay&source_url=${encodeURIComponent(source)}`
    );
  });

  it('filters by the exact URL on submit, and clears a filter with no results', async () => {
    respond = () => Response.json({ subjects: [] });
    const { user } = renderPage({ project_id: 'relay', source_url: source });
    await screen.findByText('nothing open came from that link.');
    expect(reads[0].searchParams.get('source_url')).toBe(source);
    expect(screen.getByRole('link', { name: 'clear' })).toHaveAttribute(
      'href',
      '/net/continuity?project_id=relay'
    );
    const input = screen.getByRole('textbox', { name: 'Link' });
    await user.clear(input);
    await user.type(input, 'https://example.org/p#42');
    expect(navigation.push).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'find' }));
    expect(navigation.push).toHaveBeenCalledWith(
      '/net/continuity?project_id=relay&source_url=https%3A%2F%2Fexample.org%2Fp%2342'
    );
  });

  it('retains earlier subjects and the source when retrying the next page', async () => {
    respond = url => {
      if (!url.searchParams.has('after')) {
        return Response.json({ subjects: [brief], next_after: brief.subject });
      }
      if (reads.length === 2) return Response.json({}, { status: 503 });
      return Response.json({ subjects: [{ ...brief, subject: 'other', reasons: [] }] });
    };
    const { user } = renderPage({ project_id: 'relay', source_url: source, view: 'subjects' });
    await user.click(await screen.findByRole('button', { name: 'show more' }));
    await screen.findByText("The next ones didn't load.");
    expect(screen.getByRole('article', { name: brief.subject })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'try again' }));
    await screen.findByText("Nobody has said why they're watching this yet.");
    expect(screen.getAllByRole('article')).toHaveLength(2);
    expect(screen.queryByRole('button', { name: 'show more' })).toBeNull();
    expect(reads[2].searchParams.get('after')).toBe(brief.subject);
    expect(reads[2].searchParams.get('source_url')).toBe(source);
  });

  it('never guesses a different project for a subject link', async () => {
    renderPage({ project_id: 'missing', subject: brief.subject });
    await screen.findByText("you can't see that project.");
    expect(reads).toHaveLength(0);
  });

  it('waits for a project before reading any subjects', async () => {
    projects = [];
    renderPage();
    await screen.findByText('no projects yet.');
    expect(reads).toHaveLength(0);
  });

  it('renders untrusted text literally and leaves unsafe links inert', async () => {
    respond = () =>
      Response.json({
        ...brief,
        sources: ['javascript:alert(1)', 'https://user:secret@example.org'],
        reasons: [
          { ...brief.reasons[0], why: '<b>unsafe</b>', evidence_url: 'http://example.org' },
        ],
      });
    renderPage({ project_id: 'relay', subject: brief.subject });
    const card = await screen.findByRole('article');
    expect(card).toHaveTextContent('<b>unsafe</b>');
    expect(within(card).queryByRole('link')).toBeNull();
  });
});
