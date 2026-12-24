import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useApplyMemoryCorrection: vi.fn(),
  useMemorySourceInspect: vi.fn(),
  usePreviewMemoryCorrection: vi.fn(),
}));

const toast = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
}));

vi.mock('@/lib/hooks/memory', () => hooks);
vi.mock('sonner', () => ({ toast }));
vi.mock('@/components/layout/breadcrumb', () => ({ useSetBreadcrumb: vi.fn() }));
vi.mock('./use-people', () => ({
  usePeople: () => new Map([['user-1', { user_id: 'user-1', name: 'Ada', avatar_url: null }]]),
  useProjectNames: () => new Map([['project-a', 'Shop']]),
}));

import { SourceInspectPanel } from './source-inspect-panel';

const source = {
  id: 'raw-1',
  organization_id: 'org-1',
  source_id: 'cli:manual',
  principal_id: 'user-1',
  agent_id: null,
  project_id: 'project-a',
  memory_scope: 'project' as const,
  scope_key: 'project-a',
  review_state: 'pending',
  visibility: {
    content_visible: true,
    content_redacted: false,
    policy_reason: 'same_scope_read_allowed',
  },
  lifecycle: {},
  reflection_findings: [
    {
      id: 'finding-1',
      kind: 'duplicate',
      status: 'active',
      reason: 'matches an existing project decision',
      source_ids: ['raw-1'],
      related_source_ids: ['raw-older'],
    },
  ],
  claim_records: [],
  correction_history: [
    {
      audit_event_id: 'audit-correction',
      action: 'memory.mark_stale',
      policy_reason: 'same_scope_write_allowed',
      created_at: '2026-05-14T12:00:00Z',
    },
  ],
  promotion_state: { state: 'not_promoted' },
  share_state: { state: 'none' },
  entity_type: 'episode',
  title: 'Decision note',
  raw_content: 'Raw memory body with the exact source text.',
  content_redacted: false,
  raw_content_length: 39,
  tags: ['decision'],
  metadata: { adapter_name: 'manual', memory_scope: 'project' },
  provenance: { source: 'cli' },
  capture_surface: 'cli',
  captured_at: '2026-05-14T12:00:00Z',
  created_at: '2026-05-14T12:00:00Z',
  freshness_timestamps: {
    captured_at: '2026-05-14T12:00:00Z',
    created_at: '2026-05-14T12:00:00Z',
  },
  transform_versions: { transform_version: 'v1' },
  policy_allowed: true,
  policy_reason: 'same_scope_read_allowed',
  policy_metadata: { policy_action: 'read' },
  derived_ids: ['episode-1'],
  derived_types: ['graph_entity'],
  derived_records: [
    {
      id: 'episode-1',
      record_type: 'graph_entity',
      source_action: 'memory.reflect.promote',
    },
  ],
  recent_audit_events: [
    {
      id: 'audit-1',
      organization_id: 'org-1',
      user_id: 'user-1',
      action: 'memory.recall',
      memory_scope: 'project',
      scope_key: 'project-a',
      project_id: 'project-a',
      source_surface: 'raw_recall',
      source_ids: ['cli:manual'],
      source_ids_truncated: null,
      derived_ids: ['raw-1'],
      derived_ids_truncated: null,
      policy_allowed: true,
      policy_reason: 'same_scope_read_allowed',
      details: {},
      created_at: '2026-05-14T12:10:00Z',
    },
  ],
  audit_event_count: 1,
  available_actions: [
    { action: 'correction.preview', available: true, preview_required: true },
    { action: 'share.preview', available: true, preview_required: true },
  ],
};

function setupInspect(overrides = {}) {
  hooks.useMemorySourceInspect.mockReturnValue({
    data: { ...source, ...overrides },
    error: null,
    isLoading: false,
    refetch: vi.fn(),
  });
}

describe('SourceInspectPanel', () => {
  const previewMutate = vi.fn();
  const applyMutate = vi.fn();

  beforeEach(() => {
    previewMutate.mockReset();
    applyMutate.mockReset();
    toast.success.mockReset();
    toast.error.mockReset();
    toast.warning.mockReset();
    setupInspect();
    hooks.usePreviewMemoryCorrection.mockReturnValue({
      mutateAsync: previewMutate,
      isPending: false,
    });
    hooks.useApplyMemoryCorrection.mockReturnValue({
      mutateAsync: applyMutate,
      isPending: false,
    });
  });

  it('shows the words, what came of them and what happened since', () => {
    render(<SourceInspectPanel sourceId="raw-1" />);

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Decision note');
    expect(screen.getByText('Raw memory body with the exact source text.')).toBeInTheDocument();
    expect(screen.getByText('everyone on the project')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /the memory it became/ })).toHaveAttribute(
      'href',
      '/entities/episode-1'
    );
    expect(screen.getByText('It repeats another note')).toBeInTheDocument();
    expect(screen.getByText('matches an existing project decision')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'open the other note' })).toHaveAttribute(
      'href',
      '/memory/sources/raw-older'
    );
    expect(screen.getByText(/looked something up/)).toBeInTheDocument();
    expect(screen.getByText(/this note out of date/)).toBeInTheDocument();
    expect(screen.getAllByText('same scope read allowed').length).toBeGreaterThan(0);
  });

  it('never shows the words, or the title made from them, once they are blacked out', () => {
    setupInspect({
      content_redacted: true,
      policy_allowed: false,
      policy_reason: 'lifecycle_redacted',
      title: 'SECRET TITLE',
      raw_content: 'SECRET HIDDEN TEXT',
      raw_content_length: 18,
      lifecycle: { state: 'active', flags: ['redacted'], action: 'redact' },
    });

    render(<SourceInspectPanel sourceId="raw-1" />);

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('the words are hidden.');
    expect(screen.getByText('Blacked out. Agents no longer see it.')).toBeInTheDocument();
    expect(screen.queryByText(/SECRET/)).not.toBeInTheDocument();
  });

  it('offers to bring a note back only once someone took it away', async () => {
    const { user, rerender } = render(<SourceInspectPanel sourceId="raw-1" />);
    await user.click(screen.getByRole('button', { name: 'correct or hide it' }));
    expect(screen.queryByRole('radio', { name: 'bring it back' })).not.toBeInTheDocument();

    setupInspect({ lifecycle: { state: 'active', flags: ['hidden'], action: 'hide' } });
    rerender(<SourceInspectPanel sourceId="raw-1" />);
    expect(screen.getByRole('radio', { name: 'bring it back' })).toBeInTheDocument();
  });

  it('can bring back a deleted note, whose lifecycle the server withholds', async () => {
    setupInspect({
      content_redacted: true,
      raw_content: null,
      lifecycle: {},
      metadata: { lifecycle_state: 'deleted' },
    });
    const { user } = render(<SourceInspectPanel sourceId="raw-1" />);
    await user.click(screen.getByRole('button', { name: 'correct or hide it' }));

    expect(screen.getByRole('radio', { name: 'bring it back' })).toBeInTheDocument();
  });

  it('previews before applying a correction', async () => {
    previewMutate.mockResolvedValue({
      allowed: true,
      applied: false,
      source_id: 'raw-1',
      action: 'mark_stale',
      reason: 'same_scope_write_allowed',
      target_lifecycle_state: 'contested',
      target_lifecycle_flags: [],
      updated_review_state: null,
      affected_source_ids: ['raw-1'],
      affected_derived_ids: ['episode-1'],
      reversible: true,
      recall_impact: { hidden_count: 1 },
      synthesis_impact: { hidden_count: 1 },
      audit_action: 'memory.mark_stale',
      policy_reasons: ['same_scope_write_allowed'],
      metadata: {},
    });
    applyMutate.mockResolvedValue({
      allowed: true,
      applied: true,
      source_id: 'raw-1',
      action: 'mark_stale',
      reason: 'same_scope_write_allowed',
      target_lifecycle_state: 'contested',
      target_lifecycle_flags: [],
      updated_review_state: 'pending',
      affected_source_ids: ['raw-1'],
      affected_derived_ids: ['episode-1'],
      reversible: true,
      recall_impact: { hidden_count: 1 },
      synthesis_impact: { hidden_count: 1 },
      audit_action: 'memory.mark_stale',
      policy_reasons: ['same_scope_write_allowed'],
      metadata: {},
    });

    const { user } = render(<SourceInspectPanel sourceId="raw-1" />);

    await user.click(screen.getByRole('button', { name: 'correct or hide it' }));
    await user.click(screen.getByRole('radio', { name: "it's out of date" }));
    await user.type(screen.getByRole('textbox', { name: /why/i }), 'outdated source');
    expect(screen.queryByRole('button', { name: 'mark it out of date' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'see what changes' }));

    const request = {
      sourceId: 'raw-1',
      request: expect.objectContaining({ action: 'mark_stale', reason: 'outdated source' }),
    };
    await waitFor(() => expect(previewMutate).toHaveBeenCalledWith(request));
    expect(screen.getByText('So does the one thing made from it.')).toBeInTheDocument();
    expect(applyMutate).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'mark it out of date' }));

    await waitFor(() => expect(applyMutate).toHaveBeenCalledWith(request));
    expect(toast.success).toHaveBeenCalledWith('Marked out of date');
  });

  it('asks again when the choice changes after a preview', async () => {
    previewMutate.mockResolvedValue({
      allowed: true,
      source_id: 'raw-1',
      action: 'delete',
      reason: 'same_scope_write_allowed',
      affected_derived_ids: [],
      reversible: false,
      recall_impact: { excluded_from_recall: true },
    });
    const { user } = render(<SourceInspectPanel sourceId="raw-1" />);

    await user.click(screen.getByRole('button', { name: 'correct or hide it' }));
    await user.click(screen.getByRole('radio', { name: 'delete it' }));
    await user.click(screen.getByRole('button', { name: 'see what changes' }));
    expect(await screen.findByText("This can't be undone.")).toBeInTheDocument();

    await user.click(screen.getByRole('radio', { name: 'hide it from agents' }));

    expect(screen.queryByText("This can't be undone.")).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'see what changes' })).toBeInTheDocument();
  });

  it.each([
    [{ applied: true, recall_impact: { partially_applied: true } }, 'warning'],
    [{ applied: false, reason: 'project_maintainer_required', recall_impact: {} }, 'refused'],
  ])('never calls a partial or refused correction done', async (result, outcome) => {
    const preview = {
      allowed: true,
      source_id: 'raw-1',
      action: 'redact',
      affected_derived_ids: [],
      reversible: true,
      recall_impact: { excluded_from_recall: true },
    };
    previewMutate.mockResolvedValue(preview);
    applyMutate.mockResolvedValue({ ...preview, ...result });
    const { user } = render(<SourceInspectPanel sourceId="raw-1" />);

    await user.click(screen.getByRole('button', { name: 'correct or hide it' }));
    await user.click(screen.getByRole('radio', { name: 'black out the words' }));
    await user.click(screen.getByRole('button', { name: 'see what changes' }));
    await user.click(await screen.findByRole('button', { name: 'black it out' }));

    if (outcome === 'warning') {
      await waitFor(() =>
        expect(toast.warning).toHaveBeenCalledWith(
          'Blacked out, but things made from it may still turn up in search'
        )
      );
    } else {
      expect(
        await screen.findByText("You don't have the rights to change this note.")
      ).toBeInTheDocument();
    }
    expect(toast.success).not.toHaveBeenCalled();
  });

  it('says so when a correction does not save', async () => {
    previewMutate.mockRejectedValue(new Error('500'));
    const { user } = render(<SourceInspectPanel sourceId="raw-1" />);

    await user.click(screen.getByRole('button', { name: 'correct or hide it' }));
    await user.click(screen.getByRole('radio', { name: "it's wrong" }));
    await user.click(screen.getByRole('button', { name: 'see what changes' }));

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
  });

  it('lists only the memories it became, not what it was read next to', () => {
    const record = (id: string, source_action: string) => ({ id, record_type: 'x', source_action });
    setupInspect({
      promotion_state: { state: 'promoted', promoted_id: 'became' },
      derived_records: [
        record('became', 'memory.inspect'),
        record('neighbour', 'memory.context_pack'),
        record('other-note', 'memory.recall'),
        record('shared', 'memory.share.apply'),
        record('try', 'memory.promote.preview'),
      ],
    });
    render(<SourceInspectPanel sourceId="raw-1" />);

    const links = screen.getAllByRole('link', { name: /a memory it became/ });
    expect(links.map(link => link.getAttribute('href'))).toEqual([
      '/entities/became',
      '/entities/shared',
    ]);
  });
});
