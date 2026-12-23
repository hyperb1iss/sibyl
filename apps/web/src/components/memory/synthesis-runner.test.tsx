import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useSynthesisDraft: vi.fn(),
  useSynthesisPlan: vi.fn(),
}));

const toast = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
}));

vi.mock('@/lib/hooks/memory', () => hooks);
vi.mock('sonner', () => ({ toast }));
vi.mock('@/components/ui/markdown', () => ({
  Markdown: ({ content }: { content: string }) => <div>{content}</div>,
}));

vi.mock('./use-people', () => ({
  useProjectNames: () => new Map([['project-sibyl', 'Sibyl']]),
}));

import { SynthesisRunner } from './synthesis-runner';

const planResponse = {
  run_id: 'synthesis-run-1',
  status: 'planned' as const,
  request: {
    goal: 'Summarize the roadmap',
    output_type: 'roadmap' as const,
  },
  outline: {
    title: 'Roadmap Synthesis',
    output_type: 'roadmap' as const,
    audience: 'maintainers',
    sections: [
      {
        section_id: 'section-1',
        title: 'Recommended Path',
        prompt: 'Summarize the next implementation path.',
        source_query: 'roadmap next',
        source_ids: ['raw-1', 'raw-2'],
        gaps: [],
      },
    ],
  },
  source_packs: [
    {
      section_id: 'section-1',
      title: 'Recommended Path',
      query: 'roadmap next',
      source_ids: ['raw-1', 'raw-2'],
      sources: [
        {
          id: 'raw-1',
          type: 'episode',
          name: 'Roadmap assessment',
          content_preview: 'Memory workspace comes before release gates.',
          score: 0.92,
          source: 'memory',
          origin: 'raw',
          relation: null,
          metadata: { visibility: 'private' },
        },
      ],
      hidden_count: 0,
      redaction_count: 1,
      correction_count: 1,
      correction_reasons: { mark_stale: 1 },
      freshness: { 'raw-1': '2026-05-14T12:00:00Z' },
      unresolved_claims: [],
    },
  ],
  verification: {
    status: 'pass' as const,
    source_count: 2,
    gap_count: 0,
    gaps: [],
  },
};

const draftResponse = {
  ...planResponse,
  status: 'verified' as const,
  artifact: {
    artifact_id: 'artifact-1',
    format: 'markdown' as const,
    title: 'Roadmap Synthesis',
    markdown: '## Roadmap\n\nShip the unified memory workspace.',
    json_payload: {},
    source_ids: ['raw-1', 'raw-2'],
    section_source_ids: { 'section-1': ['raw-1', 'raw-2'] },
    generated_text_hash: 'sha256:abc',
    verification: planResponse.verification,
    remembered_memory_id: 'raw-remembered',
    remembered_source_id: 'source-remembered',
  },
};

describe('SynthesisRunner', () => {
  beforeEach(() => {
    class MockResizeObserver {
      observe = vi.fn();
      unobserve = vi.fn();
      disconnect = vi.fn();
    }

    global.ResizeObserver = MockResizeObserver as unknown as typeof ResizeObserver;
    toast.success.mockReset();
    toast.error.mockReset();
    hooks.useSynthesisPlan.mockReturnValue({
      mutateAsync: vi.fn().mockResolvedValue(planResponse),
      isPending: false,
    });
    hooks.useSynthesisDraft.mockReturnValue({
      mutateAsync: vi.fn().mockResolvedValue(draftResponse),
      isPending: false,
    });
  });

  it('plans what someone asks for and shows what each section stands on', async () => {
    const { user } = render(<SynthesisRunner />);

    expect(screen.getByRole('button', { name: 'plan it' })).toBeDisabled();
    await user.type(screen.getByLabelText('What do you want written?'), 'Summarize the roadmap');
    await user.type(screen.getByLabelText('who is it for?'), 'maintainers');
    await user.click(screen.getByRole('button', { name: 'plan it' }));

    expect(hooks.useSynthesisPlan().mutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({
        goal: 'Summarize the roadmap',
        audience: 'maintainers',
        output_type: 'documentation',
        depth: 'standard',
      })
    );
    expect(await screen.findByDisplayValue('Recommended Path')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      'one section, from 2 memories.'
    );
    expect(screen.getByRole('link', { name: /^Roadmap assessment/ })).toHaveAttribute(
      'href',
      '/memory/sources/raw-1'
    );
  });

  it('starts from a template without losing the rest of the request', async () => {
    const { user } = render(<SynthesisRunner />);

    await user.click(screen.getByRole('button', { name: /what shipped/ }));
    await user.click(screen.getByRole('button', { name: 'plan it' }));

    expect(hooks.useSynthesisPlan().mutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({
        output_type: 'release_notes',
        audience: 'the people who use it',
        constraints: ['group by Added', 'Changed', 'Fixed'],
        max_sections: 5,
      })
    );
  });

  it('writes the outline as it was changed, then keeps the document where someone says', async () => {
    const draftMutation = vi
      .fn()
      .mockResolvedValueOnce({
        ...draftResponse,
        artifact: {
          ...draftResponse.artifact,
          remembered_memory_id: null,
          remembered_source_id: null,
        },
      })
      .mockResolvedValueOnce(draftResponse);
    hooks.useSynthesisDraft.mockReturnValue({ mutateAsync: draftMutation, isPending: false });

    const { user } = render(<SynthesisRunner />);
    await user.type(screen.getByLabelText('What do you want written?'), 'Summarize the roadmap');
    await user.click(screen.getByRole('button', { name: 'plan it' }));

    const title = await screen.findByLabelText('section 1');
    await user.clear(title);
    expect(screen.getByRole('button', { name: 'write it' })).toBeDisabled();
    await user.type(title, 'Unified Memory UX');
    await user.click(screen.getByText('insist on certain sources'));
    await user.type(screen.getByLabelText(/their IDs/), 'raw-1, raw-2');
    await user.click(screen.getByRole('button', { name: 'write it' }));

    const sections = [
      expect.objectContaining({
        title: 'Unified Memory UX',
        required_source_ids: ['raw-1', 'raw-2'],
      }),
    ];
    expect(draftMutation).toHaveBeenLastCalledWith(
      expect.objectContaining({
        goal: 'Summarize the roadmap',
        remember: false,
        required_sections: sections,
      })
    );
    expect(await screen.findByText(/Ship the unified memory workspace/i)).toBeInTheDocument();
    expect(
      screen.getByText(/left out because someone marked them out of date/)
    ).toBeInTheDocument();

    expect(screen.queryByText(/only you can read/)).not.toBeInTheDocument();
    await user.click(screen.getByRole('combobox', { name: 'who can read it?' }));
    await user.click(await screen.findByRole('option', { name: 'everyone on a project' }));
    expect(screen.getByText(/only you can read/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'keep it' })).toBeDisabled();
    await user.click(screen.getByRole('combobox', { name: 'which project?' }));
    await user.click(await screen.findByRole('option', { name: 'Sibyl' }));
    await user.click(screen.getByRole('button', { name: 'keep it' }));

    expect(draftMutation).toHaveBeenLastCalledWith(
      expect.objectContaining({
        goal: 'Summarize the roadmap',
        remember: true,
        memory_scope: 'project',
        scope_key: 'project-sibyl',
        tags: ['synthesis'],
        required_sections: sections,
      })
    );
    expect(await screen.findByRole('link', { name: 'see it in memory' })).toHaveAttribute(
      'href',
      '/memory/sources/source-remembered'
    );
  });

  it('keeps what someone typed when planning fails', async () => {
    hooks.useSynthesisPlan.mockReturnValue({
      mutateAsync: vi.fn().mockRejectedValue(new Error('{"detail":"boom"}')),
      isPending: false,
    });
    const { user } = render(<SynthesisRunner />);

    await user.type(screen.getByLabelText('What do you want written?'), 'Summarize the roadmap');
    await user.click(screen.getByRole('button', { name: 'plan it' }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Couldn't plan that. Try again."));
    expect(screen.getByLabelText('What do you want written?')).toHaveValue('Summarize the roadmap');
  });
});
