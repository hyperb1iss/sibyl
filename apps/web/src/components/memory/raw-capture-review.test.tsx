import { useSyncExternalStore } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useRawCaptures: vi.fn(),
  useRawCapture: vi.fn(),
}));
const useEntity = vi.hoisted(() => vi.fn());
const preview = vi.hoisted(() => vi.fn());
const role = vi.hoisted(() => vi.fn());

const address = vi.hoisted(() => ({ changed: () => undefined as unknown }));

vi.mock('next/navigation', () => ({
  usePathname: () => '/memory/captures',
  // Next keeps the search params in step with the history API.
  useSearchParams: () => {
    const search = useSyncExternalStore(
      changed => {
        address.changed = changed;
        return () => undefined;
      },
      () => window.location.search
    );
    return new URLSearchParams(search);
  },
}));

vi.mock('@/components/layout/capture-memory-context', () => ({
  useCaptureMemory: () => ({ openCaptureMemory: vi.fn() }),
}));
vi.mock('@/lib/hooks/memory', () => ({
  ...hooks,
  usePreviewMemoryCorrection: () => ({ mutateAsync: preview, isPending: false }),
  useApplyMemoryCorrection: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));
vi.mock('@/lib/permissions', () => ({ useOrgRole: role }));
vi.mock('@/lib/hooks/graph', () => ({ useEntity }));
vi.mock('./use-people', () => ({
  usePeople: () => new Map([['user-1', { user_id: 'user-1', name: 'Ada' }]]),
  useProjectNames: () => new Map(),
}));

import { RawCaptureReview } from './raw-capture-review';

const captureList = {
  captures: [
    {
      id: 'raw-1',
      entity_id: 'episode_123',
      title: 'Quick memory',
      entity_type: 'episode',
      tags: ['alpha'],
      metadata: { capture_mode: 'quick', capture_surface: 'dashboard' },
      capture_surface: 'dashboard',
      review_state: 'pending',
      created_by_user_id: 'user-1',
      created_at: '2026-04-14T16:00:00Z',
    },
    {
      id: 'raw-2',
      entity_id: null,
      title: 'Deep thought',
      entity_type: 'pattern',
      tags: ['beta'],
      metadata: { capture_mode: 'quick', capture_surface: 'cli' },
      capture_surface: 'cli',
      review_state: 'pending',
      created_by_user_id: null,
      created_at: '2026-04-14T15:30:00Z',
    },
  ],
  limit: 200,
  offset: 0,
  has_more: false,
};

const words: Record<string, string> = {
  'raw-1': 'remember this exact text from the dashboard',
  'raw-2': 'remember this exact text from the terminal',
};

function visit(search: string) {
  window.history.replaceState(null, '', `/memory/captures${search}`);
}

function row(name: RegExp) {
  return within(screen.getByRole('navigation', { name: 'Raw notes' })).queryByRole('link', {
    name,
  });
}

function listed(captures: unknown[], rest = {}) {
  return { data: { ...captureList, captures, ...rest }, isLoading: false, error: null };
}

describe('RawCaptureReview', () => {
  beforeEach(() => {
    visit('');
    for (const method of ['pushState', 'replaceState'] as const) {
      vi.spyOn(window.history, method).mockImplementation((...args) => {
        History.prototype[method].apply(window.history, args);
        address.changed();
      });
    }
    useEntity.mockReturnValue({
      data: { id: 'episode_123', metadata: { raw_memory_id: 'raw-1' } },
      error: null,
    });
    role.mockReturnValue('member');
    preview.mockReset().mockReturnValue(new Promise(() => undefined));
    hooks.useRawCaptures.mockReturnValue(listed(captureList.captures));
    hooks.useRawCapture.mockImplementation((id: string) => {
      const found = captureList.captures.find(capture => capture.id === id);
      return {
        data: found && { ...found, raw_content: words[id] },
        isLoading: false,
        error: found ? null : new Error('404'),
      };
    });
  });

  it('opens the newest note with its exact words', () => {
    render(<RawCaptureReview />);

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('two raw notes.');
    expect(screen.getByRole('heading', { level: 2, name: 'Quick memory' })).toBeInTheDocument();
    expect(screen.getByText(words['raw-1'])).toBeInTheDocument();
  });

  it('puts the note someone opens in the address', async () => {
    const { user } = render(<RawCaptureReview />);

    await user.click(row(/deep thought/i) as HTMLElement);

    expect(window.location.search).toBe('?id=raw-2');
    expect(screen.getByText(words['raw-2'])).toBeInTheDocument();
  });

  it('moves on from a note the search hides', async () => {
    visit('?id=raw-2');
    const { user } = render(<RawCaptureReview />);

    await user.type(screen.getByRole('searchbox', { name: 'Find a note' }), 'alpha');

    expect(window.location.search).toBe('?id=raw-1');
    expect(screen.getByText(words['raw-1'])).toBeInTheDocument();
  });

  it('narrows to notes that did not become a memory yet, and keeps that in the address', async () => {
    const { user } = render(<RawCaptureReview />);

    await user.click(screen.getByRole('button', { name: 'filter' }));
    await user.click(screen.getByRole('button', { name: 'not yet' }));

    expect(window.location.search).toBe('?link=unlinked');
    expect(row(/deep thought/i)).toBeInTheDocument();
    expect(row(/quick memory/i)).not.toBeInTheDocument();
    expect(screen.getByText(words['raw-2'])).toBeInTheDocument();
  });

  it('starts filtered when the address says so', () => {
    visit('?link=unlinked');
    render(<RawCaptureReview />);

    expect(screen.getByRole('button', { name: 'filter (1)' })).toBeInTheDocument();
    expect(screen.getByText(words['raw-2'])).toBeInTheDocument();
    expect(screen.queryByText(words['raw-1'])).not.toBeInTheDocument();
  });

  it('steps to the next note', async () => {
    const { user } = render(<RawCaptureReview />);

    expect(screen.getByRole('button', { name: 'newer' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'older' }));

    expect(window.location.search).toBe('?id=raw-2');
  });

  it('does not silently hide notes that were put off', () => {
    visit('?link=unlinked');
    hooks.useRawCaptures.mockReturnValue(
      listed(captureList.captures.map(capture => ({ ...capture, review_state: 'deferred' })))
    );
    render(<RawCaptureReview />);

    expect(row(/deep thought/i)).toBeInTheDocument();
  });

  it('opens a linked note that is older than the list reaches', () => {
    visit('?id=raw-2');
    hooks.useRawCaptures.mockReturnValue(
      listed(captureList.captures.slice(0, 1), { has_more: true })
    );
    render(<RawCaptureReview />);

    expect(window.location.search).toBe('?id=raw-2');
    expect(screen.getByText(words['raw-2'])).toBeInTheDocument();
  });

  it('corrects the note agents recall, not the copy its writer kept', async () => {
    useEntity.mockReturnValue({
      data: { id: 'episode_123', metadata: { raw_memory_id: 'raw-original' } },
      isLoading: false,
    });
    const { user } = render(<RawCaptureReview />);

    await user.click(screen.getByRole('button', { name: 'correct or hide it' }));
    await user.click(screen.getByRole('radio', { name: 'black out the words' }));
    await user.click(screen.getByRole('button', { name: 'see what changes' }));

    expect(useEntity).toHaveBeenLastCalledWith('episode_123');
    expect(preview).toHaveBeenCalledExactlyOnceWith({
      sourceId: 'raw-original',
      request: expect.objectContaining({ action: 'redact' }),
    });
  });

  it('corrects the copy itself once the memory is gone, though its last words are still cached', async () => {
    useEntity.mockReturnValue({
      data: { id: 'episode_123', metadata: { raw_memory_id: 'raw-original' } },
      error: new Error('{"error":"not_found","message":"Entity not found"}'),
    });
    const { user } = render(<RawCaptureReview />);

    expect(screen.queryByRole('link', { name: 'open the memory it became' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'correct or hide it' }));
    await user.click(screen.getByRole('radio', { name: 'delete it' }));
    await user.click(screen.getByRole('button', { name: 'see what changes' }));

    expect(preview).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ sourceId: 'raw-1' }));
  });

  it('offers another try, not the copy, when the memory did not load', async () => {
    const refetch = vi.fn();
    const error = new Error('{"error":"internal_error","message":"The server had a problem."}');
    useEntity.mockReturnValue({ data: undefined, error, refetch });
    const { user } = render(<RawCaptureReview />);

    expect(screen.getByRole('alert')).toHaveTextContent('The server had a problem.');
    expect(screen.queryByRole('button', { name: 'correct or hide it' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'try again' }));

    expect(refetch).toHaveBeenCalledOnce();
  });

  it('can bring back a note that was deleted', async () => {
    const [first] = captureList.captures;
    hooks.useRawCapture.mockReturnValue({
      data: {
        ...first,
        title: '',
        raw_content: '',
        content_redacted: true,
        metadata: { lifecycle_state: 'deleted', lifecycle_flags: ['hidden'] },
      },
    });
    const { user } = render(<RawCaptureReview />);

    await user.click(screen.getByRole('button', { name: 'correct or hide it' }));
    await user.click(screen.getByRole('radio', { name: 'bring it back' }));
    await user.click(screen.getByRole('button', { name: 'see what changes' }));

    expect(preview).toHaveBeenCalledExactlyOnceWith({
      sourceId: 'raw-1',
      request: expect.objectContaining({ action: 'restore' }),
    });
  });

  it('leaves deleting a memory with no note behind it to its own page', () => {
    useEntity.mockReturnValue({ data: { id: 'episode_123', metadata: {} }, isLoading: false });
    render(<RawCaptureReview />);

    expect(screen.queryByRole('button', { name: 'correct or hide it' })).toBeNull();
    expect(screen.getByRole('link', { name: 'open the memory it became' })).toBeInTheDocument();
  });

  it('corrects a note that is no copy without asking what became of it', async () => {
    const [first] = captureList.captures;
    hooks.useRawCapture.mockReturnValue({
      data: {
        ...first,
        entity_type: 'raw_memory',
        raw_content: 'an email',
        metadata: { projected_capture_id: 'copy-1' },
      },
    });
    preview.mockResolvedValue({
      allowed: true,
      action: 'delete',
      source_id: 'raw-1',
      reversible: true,
      recall_impact: { excluded_from_recall: true },
      affected_derived_ids: [],
    });
    const { user } = render(<RawCaptureReview />);

    expect(useEntity).toHaveBeenLastCalledWith('');
    expect(screen.getByRole('link', { name: 'open the memory it became' })).toHaveAttribute(
      'href',
      '/entities/episode_123'
    );
    await user.click(screen.getByRole('button', { name: 'correct or hide it' }));
    await user.click(screen.getByRole('radio', { name: 'delete it' }));
    await user.click(screen.getByRole('button', { name: 'see what changes' }));

    expect(await screen.findByText(/may still have a private copy/)).toBeInTheDocument();
    expect(preview).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ sourceId: 'raw-1' }));
  });

  it('waits to know which note that is', () => {
    useEntity.mockReturnValue({ data: undefined, isLoading: true });
    render(<RawCaptureReview />);

    expect(screen.queryByRole('button', { name: 'correct or hide it' })).toBeNull();
  });

  it('asks nothing of anyone, and offers to correct a note', () => {
    render(<RawCaptureReview />);

    expect(
      screen.queryByRole('button', { name: /defer|return to queue/i })
    ).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'correct or hide it' })).toBeInTheDocument();
  });

  it("links to a note's history only for those who may open it", () => {
    const { unmount } = render(<RawCaptureReview />);
    expect(screen.queryByRole('link', { name: 'its history' })).toBeNull();
    unmount();

    role.mockReturnValue('admin');
    render(<RawCaptureReview />);
    expect(screen.getByRole('link', { name: 'its history' })).toHaveAttribute(
      'href',
      '/memory/sources/raw-1'
    );
  });

  it('hides the words of a deleted note, and the way to a memory that went with it', () => {
    const [first] = captureList.captures;
    const gone = { ...first, title: '', content_redacted: true };
    hooks.useRawCaptures.mockReturnValue(listed([gone]));
    hooks.useRawCapture.mockReturnValue({ data: { ...gone, raw_content: '' } });
    role.mockReturnValue('owner');
    render(<RawCaptureReview />);

    expect(row(/the words are hidden/i)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'the words are hidden.' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'open the memory it became' })).toBeNull();
    expect(screen.getByRole('link', { name: 'see what happened' })).toBeInTheDocument();
  });
});
