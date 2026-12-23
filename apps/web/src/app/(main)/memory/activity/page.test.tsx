import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@/test/utils';

const navigationState = vi.hoisted(() => ({
  searchParams: new URLSearchParams(),
}));

const hooks = vi.hoisted(() => ({
  projectContext: { selectedProjects: ['project-a'], isAll: false, scopeReady: true },
  useMemoryAudit: vi.fn(),
  useMemorySpaces: vi.fn(),
  useRawCaptures: vi.fn(),
}));

vi.mock('next/navigation', () => ({
  usePathname: () => '/memory/activity',
  useSearchParams: () => navigationState.searchParams,
}));

vi.mock('@/lib/project-context', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/project-context')>()),
  useProjectContext: () => hooks.projectContext,
}));

vi.mock('@/lib/hooks/memory', () => hooks);

import { MemoryActivityContent } from './activity-content';

const baseCapture = {
  entity_id: null,
  entity_type: 'episode',
  tags: [],
  created_by_user_id: 'user-1',
  created_at: '2026-05-14T12:00:00Z',
  review_state: 'pending' as const,
};

const captures = {
  captures: [
    {
      ...baseCapture,
      id: 'raw-private',
      title: 'Terminal capture',
      metadata: { memory_scope: 'private' },
      capture_surface: 'cli',
    },
    {
      ...baseCapture,
      id: 'raw-project',
      title: 'Project runbook note',
      metadata: { memory_scope: 'project' },
      capture_surface: 'dashboard',
    },
  ],
  limit: 24,
  offset: 0,
  has_more: false,
};

const pendingCaptures = {
  ...captures,
  captures: [
    {
      ...baseCapture,
      id: 'review-project',
      title: 'Review policy update',
      metadata: { memory_scope: 'project' },
      capture_surface: 'reflection_candidate',
    },
  ],
};

const importCaptures = {
  ...captures,
  captures: [
    {
      ...baseCapture,
      id: 'import-project',
      title: 'Mailbox import',
      metadata: { memory_scope: 'project', adapter_name: 'mbox' },
      capture_surface: 'source_import',
    },
  ],
};

const reflectionCaptures = {
  ...captures,
  captures: [
    {
      ...baseCapture,
      id: 'reflection-project',
      title: 'Decision candidate',
      metadata: { memory_scope: 'project' },
      capture_surface: 'reflection_candidate',
    },
  ],
};

const audit = {
  events: [
    {
      id: 'audit-recall',
      organization_id: 'org-1',
      user_id: 'user-1',
      action: 'memory.recall',
      memory_scope: 'project',
      scope_key: 'project-a',
      project_id: 'project-a',
      source_surface: 'raw_recall',
      source_ids: ['raw-project'],
      source_ids_truncated: null,
      derived_ids: ['raw-project'],
      derived_ids_truncated: null,
      policy_allowed: true,
      policy_reason: 'same_scope_read_allowed',
      details: {},
      created_at: '2026-05-14T12:05:00Z',
    },
    {
      id: 'audit-access',
      organization_id: 'org-1',
      user_id: 'user-1',
      action: 'memory.access.preview',
      memory_scope: 'project',
      scope_key: 'project-a',
      project_id: 'project-a',
      source_surface: 'memory_access_preview',
      source_ids: ['raw-project'],
      source_ids_truncated: null,
      derived_ids: ['space-1'],
      derived_ids_truncated: null,
      policy_allowed: true,
      policy_reason: 'same_scope_read_allowed',
      details: {},
      created_at: '2026-05-14T12:06:00Z',
    },
    {
      id: 'audit-private',
      organization_id: 'org-1',
      user_id: 'user-1',
      action: 'memory.remember',
      memory_scope: 'private',
      scope_key: null,
      project_id: null,
      source_surface: 'cli',
      source_ids: ['raw-private'],
      source_ids_truncated: null,
      derived_ids: ['raw-private'],
      derived_ids_truncated: null,
      policy_allowed: true,
      policy_reason: 'same_scope_write_allowed',
      details: {},
      created_at: '2026-05-14T12:07:00Z',
    },
    {
      id: 'audit-dream',
      organization_id: 'org-1',
      user_id: 'user-1',
      action: 'memory.reflect.dream_promote',
      memory_scope: 'project',
      scope_key: 'project-a',
      project_id: 'project-a',
      source_surface: 'reflection_dream_cycle',
      source_ids: ['reflection-project'],
      source_ids_truncated: null,
      derived_ids: ['entity-project'],
      derived_ids_truncated: null,
      policy_allowed: true,
      policy_reason: 'auto_promote_candidate',
      details: { run_id: 'reflection_dream:org-1:run-1' },
      created_at: '2026-05-14T12:08:00Z',
    },
  ],
  limit: 50,
};

const spaces = {
  spaces: [
    {
      id: 'space-1',
      organization_id: 'org-1',
      memory_scope: 'project' as const,
      scope_key: 'project-a',
      name: 'Project Memory',
      description: null,
      state: 'active' as const,
      disabled_reason: null,
      metadata: {},
      created_by_user_id: 'user-1',
      created_at: '2026-05-14T12:00:00Z',
      updated_at: '2026-05-14T12:00:00Z',
      members: [
        {
          id: 'member-1',
          organization_id: 'org-1',
          space_id: 'space-1',
          principal_type: 'agent',
          principal_id: 'codex',
          role: 'reader',
          permissions: ['recall'],
          expires_at: null,
          created_by_user_id: 'user-1',
          created_at: '2026-05-14T12:00:00Z',
          updated_at: '2026-05-14T12:00:00Z',
        },
      ],
    },
  ],
};

describe('MemoryActivityContent', () => {
  beforeEach(() => {
    navigationState.searchParams = new URLSearchParams();
    hooks.useRawCaptures.mockClear();
    hooks.projectContext = { selectedProjects: ['project-a'], isAll: false, scopeReady: true };
    hooks.useRawCaptures.mockImplementation((params?: Record<string, unknown>) => {
      if (params?.capture_surface === 'source_import') {
        return { data: importCaptures, isLoading: false, error: null };
      }
      if (params?.capture_surface === 'reflection_candidate') {
        return { data: reflectionCaptures, isLoading: false, error: null };
      }
      if ('review_state' in (params ?? {})) {
        return { data: pendingCaptures, isLoading: false, error: null };
      }
      return { data: captures, isLoading: false, error: null };
    });
    hooks.useMemoryAudit.mockReturnValue({ data: audit, isLoading: false, error: null });
    hooks.useMemorySpaces.mockReturnValue({ data: spaces, isLoading: false, error: null });
  });

  it('scopes captures, imports and reflection candidates to the selected projects', () => {
    hooks.projectContext.selectedProjects = ['a', 'b'];
    render(<MemoryActivityContent />);
    for (const [params, options] of hooks.useRawCaptures.mock.calls) {
      expect(params).toMatchObject({ project_ids: ['a', 'b'] });
      expect(options).toMatchObject({ enabled: true, keepPreviousResults: false });
    }
    expect(screen.getByText(/2 selected projects/)).toBeInTheDocument();
  });

  it('labels an explicit All Projects capture view', () => {
    hooks.projectContext = { selectedProjects: [], isAll: true, scopeReady: true };
    render(<MemoryActivityContent />);
    for (const [params] of hooks.useRawCaptures.mock.calls) {
      expect(params).toMatchObject({ project_ids: undefined });
    }
    expect(screen.getByText('All Projects')).toBeInTheDocument();
  });

  it('tells what came in, what was noticed and who is let in', () => {
    render(<MemoryActivityContent />);

    expect(screen.getByRole('link', { name: 'every raw note' })).toHaveAttribute(
      'href',
      '/memory/captures'
    );
    expect(screen.getByRole('link', { name: /write a document/i })).toHaveAttribute(
      'href',
      '/memory/synthesize'
    );
    expect(screen.getByRole('link', { name: /import a mailbox/i })).toHaveAttribute(
      'href',
      '/memory/imports'
    );
    expect(screen.getByRole('link', { name: 'Terminal capture' })).toHaveAttribute(
      'href',
      '/memory/captures?id=raw-private'
    );
    expect(screen.getByRole('link', { name: 'Mailbox import' })).toBeInTheDocument();
    expect(screen.getAllByRole('link', { name: 'Decision candidate' }).length).toBeGreaterThan(0);
    expect(screen.getByText('Codex')).toBeInTheDocument();
  });

  it('says it once when a note and the record of saving it both arrive', () => {
    render(<MemoryActivityContent />);

    expect(screen.getAllByRole('link', { name: 'Terminal capture' })).toHaveLength(1);
  });

  it('narrows the timeline by who can read it', async () => {
    const { user } = render(<MemoryActivityContent />);
    const readers = within(screen.getByRole('group', { name: 'who can read it' }));

    await user.click(readers.getByRole('button', { name: /^a project/ }));

    expect(screen.getAllByRole('link', { name: 'Project runbook note' }).length).toBeGreaterThan(0);
    expect(screen.queryByText('Terminal capture')).not.toBeInTheDocument();
  });

  it('keeps showing notes to people who may not see who read them', () => {
    hooks.useMemoryAudit.mockReturnValue({
      data: undefined,
      isLoading: false,
      error: new Error('403'),
    });
    hooks.useMemorySpaces.mockReturnValue({
      data: undefined,
      isLoading: false,
      error: new Error('403'),
    });
    render(<MemoryActivityContent />);

    expect(screen.getByRole('link', { name: 'Terminal capture' })).toBeInTheDocument();
    expect(screen.getByText(/only shown to owners and admins/)).toBeInTheDocument();
  });
});
