import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useHealth: vi.fn(),
  useJobs: vi.fn(),
  useRunMaintenanceJob: vi.fn(),
  useStats: vi.fn(),
  useTelemetrySummary: vi.fn(),
}));

const toast = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
}));

vi.mock('@/lib/hooks', () => hooks);
vi.mock('sonner', () => ({ toast }));

import SystemStatusPage from './page';

const idle = {
  count: 0,
  errors: 0,
  slow: 0,
  error_rate: 0,
  avg_ms: 0,
  p50_ms: 0,
  p95_ms: 0,
  p99_ms: 0,
  max_ms: 0,
};

describe('SystemStatusPage', () => {
  beforeEach(() => {
    hooks.useTelemetrySummary.mockReturnValue({
      data: {
        summaries: {
          api: { ...idle, count: 200, errors: 3, error_rate: 0.015, p95_ms: 122.6 },
          surreal: { ...idle, count: 900, p95_ms: 8.2 },
          memory: idle,
          llm: { ...idle, count: 4, p95_ms: 1840 },
        },
        trends: [],
      },
      isLoading: false,
    });
    toast.success.mockReset();
    toast.error.mockReset();

    hooks.useHealth.mockReturnValue({
      data: {
        status: 'healthy',
        server_name: 'sibyl',
        uptime_seconds: 321,
        graph_connected: true,
        errors: [],
      },
      isLoading: false,
      error: null,
      refetch: vi.fn(),
    });
    hooks.useStats.mockReturnValue({
      data: {
        total_entities: 2908,
        entity_counts: {
          task: 1505,
          episode: 766,
        },
      },
      isLoading: false,
    });
    hooks.useJobs.mockReturnValue({
      data: {
        jobs: [
          {
            job_id: 'priority_decay:org-123',
            function: 'priority_decay',
            status: 'queued',
            enqueue_time: '2026-04-14T15:30:00Z',
            start_time: null,
            finish_time: null,
            error: null,
          },
          {
            job_id: 'reflection_dream:org-123',
            function: 'run_reflection_dream_cycle',
            status: 'complete',
            enqueue_time: '2026-04-14T15:45:00Z',
            start_time: '2026-04-14T15:45:01Z',
            finish_time: '2026-04-14T15:45:06Z',
            error: null,
          },
        ],
        total: 2,
      },
      isLoading: false,
    });
    hooks.useRunMaintenanceJob.mockReturnValue({
      mutateAsync: vi.fn().mockResolvedValue({
        job_id: 'priority_decay:org-123',
        function: 'priority_decay',
        status: 'queued',
        message: 'Forgetting sweep queued',
      }),
      isPending: false,
    });
  });

  it('leads with the verdict', () => {
    render(<SystemStatusPage />);

    expect(
      screen.getByRole('heading', { level: 1, name: "everything's working." })
    ).toBeInTheDocument();
    expect(screen.getByText('Up for 5m.')).toBeInTheDocument();
  });

  it('says what is wrong instead when the graph is unreachable', () => {
    hooks.useHealth.mockReturnValue({
      data: {
        status: 'unhealthy',
        server_name: 'sibyl',
        uptime_seconds: 321,
        graph_connected: false,
        errors: ['Connection refused'],
      },
      isLoading: false,
      error: null,
      refetch: vi.fn(),
    });
    render(<SystemStatusPage />);

    expect(
      screen.getByRole('heading', { level: 1, name: "Sibyl can't reach its memory." })
    ).toBeInTheDocument();
    expect(screen.getByText('Connection refused')).toBeInTheDocument();
  });

  it('shows how fast each part has been, and which have had nothing to do', () => {
    render(<SystemStatusPage />);

    expect(hooks.useTelemetrySummary).toHaveBeenCalledWith({
      window_seconds: 900,
      rollup_limit: 120,
    });
    const timing = (part: string) =>
      screen.getByText(part, { selector: 'dt' }).nextElementSibling?.textContent;
    expect(timing('server')).toBe('123 ms');
    expect(timing('database')).toBe('8 ms');
    expect(timing('memory')).toBe('idle');
    expect(timing('models')).toBe('1.8 s');
    expect(screen.getByText('3 failed')).toBeInTheDocument();
  });

  it('counts what is stored and says when each chore last ran', () => {
    render(<SystemStatusPage />);

    expect(screen.getByText('1,505').parentElement).toHaveTextContent('tasks');
    expect(screen.getByRole('button', { name: 'forget stale memories' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'rehearse a dream' })).toBeEnabled();
    expect(screen.getByText(/waiting to start/)).toBeInTheDocument();
    expect(screen.getByText(/last run: done/)).toBeInTheDocument();
  });

  it('queues a forgetting sweep from the admin panel', async () => {
    const mutateAsync = vi.fn().mockResolvedValue({
      job_id: 'priority_decay:org-123',
      function: 'priority_decay',
      status: 'queued',
      message: 'Forgetting sweep queued',
    });
    hooks.useRunMaintenanceJob.mockReturnValue({
      mutateAsync,
      isPending: false,
    });

    const { user } = render(<SystemStatusPage />);

    await user.click(screen.getByRole('button', { name: 'forget stale memories' }));

    expect(mutateAsync).toHaveBeenCalledWith({ action: 'forget' });
    expect(toast.success).toHaveBeenCalledWith('Forgetting sweep queued');
  });

  it('queues a reflection dream dry-run from the admin panel', async () => {
    const mutateAsync = vi.fn().mockResolvedValue({
      job_id: 'reflection_dream:org-123',
      function: 'run_reflection_dream_cycle',
      status: 'queued',
      message: 'Reflection dream cycle queued',
    });
    hooks.useRunMaintenanceJob.mockReturnValue({
      mutateAsync,
      isPending: false,
    });

    const { user } = render(<SystemStatusPage />);

    await user.click(screen.getByRole('button', { name: 'rehearse a dream' }));

    expect(mutateAsync).toHaveBeenCalledWith({ action: 'reflect' });
    expect(toast.success).toHaveBeenCalledWith('Reflection dream cycle queued');
  });
});
