import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { OrgMetricsResponse, StatsResponse } from '@/lib/api';
import { render, screen } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useHealth: vi.fn(),
  useMe: vi.fn(),
  useOrgMetrics: vi.fn(),
  useSetupStatus: vi.fn(),
  useStats: vi.fn(),
  useCaptureMemory: vi.fn(),
  useProjectFilters: vi.fn(),
}));

vi.mock('@/lib/hooks', () => hooks);
vi.mock('@/lib/project-context', () => hooks);
vi.mock('@/components/layout/capture-memory-context', () => hooks);
vi.mock('@/components/dashboard', () => ({
  ConnectAgentModal: ({ open }: { open: boolean }) =>
    open ? <div data-testid="connect-modal" /> : null,
}));
// The lanes fetch their own work and are tested beside it.
vi.mock('@/components/streams/streams-view', () => ({
  StreamsView: ({ projectIds }: { projectIds?: string[] }) => (
    <div data-testid="streams">{projectIds?.join()}</div>
  ),
}));

import { DashboardContent } from './dashboard-content';

const stats: StatsResponse = { entity_counts: { pattern: 3, task: 10 }, total_entities: 13 };
const orgMetrics: OrgMetricsResponse = {
  total_projects: 2,
  total_tasks: 10,
  status_distribution: { backlog: 0, todo: 2, doing: 3, blocked: 1, review: 1, done: 4 },
  priority_distribution: { critical: 1, high: 2, medium: 3, low: 4, someday: 0 },
  completion_rate: 40,
  top_assignees: [],
  tasks_created_last_7d: 2,
  tasks_completed_last_7d: 4,
  velocity_trend: [],
  projects_summary: [
    { id: 'orders', name: 'Orders', todo: 0, doing: 1, blocked: 1, review: 0 },
    { id: 'mobile', name: 'Mobile', todo: 2, doing: 2, blocked: 0, review: 1 },
  ] as OrgMetricsResponse['projects_summary'],
};
const healthy = {
  status: 'healthy',
  server_name: 'sibyl',
  uptime_seconds: 123,
  graph_connected: true,
  entity_counts: {},
  errors: [] as string[],
};

function me(isAdmin: boolean) {
  return {
    data: { user: { id: 'u1', name: 'Ada', is_admin: isAdmin }, organization: null },
  };
}

describe('DashboardContent', () => {
  const openCaptureMemory = vi.fn();

  beforeEach(() => {
    openCaptureMemory.mockReset();
    hooks.useProjectFilters.mockReturnValue(undefined);
    hooks.useHealth.mockReturnValue({ data: healthy });
    hooks.useStats.mockReturnValue({ data: stats });
    hooks.useMe.mockReturnValue(me(true));
    hooks.useSetupStatus.mockReturnValue({ data: { providers_configured: true } });
    hooks.useOrgMetrics.mockReturnValue({ data: orgMetrics });
    hooks.useCaptureMemory.mockReturnValue({ openCaptureMemory });
  });

  it('shows the streams of the projects in view', () => {
    hooks.useProjectFilters.mockReturnValue(['mobile']);
    render(<DashboardContent initialStats={stats} />);

    expect(screen.getByTestId('streams')).toHaveTextContent('mobile');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('says so when the server cannot reach its database', () => {
    hooks.useHealth.mockReturnValue({
      data: { ...healthy, status: 'unhealthy', graph_connected: false, errors: ['refused'] },
    });
    render(<DashboardContent initialStats={stats} />);

    expect(screen.getByRole('alert')).toHaveTextContent("Sibyl can't reach its database.");
    expect(screen.getByRole('alert')).toHaveTextContent('refused');
  });

  it('does not take unavailable counts for an empty organization', () => {
    hooks.useStats.mockReturnValue({ data: undefined, isError: true });
    hooks.useOrgMetrics.mockReturnValue({ data: undefined, isError: true });
    render(<DashboardContent />);

    expect(screen.queryByText('connect your tools')).not.toBeInTheDocument();
    expect(screen.getByTestId('streams')).toBeInTheDocument();
  });

  describe('first run', () => {
    function firstRunAs(isAdmin: boolean, providersConfigured: boolean) {
      hooks.useStats.mockReturnValue({ data: { entity_counts: {}, total_entities: 0 } });
      hooks.useOrgMetrics.mockReturnValue({ data: { ...orgMetrics, total_tasks: 0 } });
      hooks.useMe.mockReturnValue(me(isAdmin));
      hooks.useSetupStatus.mockReturnValue({ data: { providers_configured: providersConfigured } });
      return render(<DashboardContent />);
    }

    it('points a team member at connecting, never at provider keys', async () => {
      const { user } = firstRunAs(false, false);

      await user.click(await screen.findByRole('button', { name: /connect/i }));
      expect(screen.getByTestId('connect-modal')).toBeInTheDocument();
      expect(screen.queryByText(/AI models|key/i)).not.toBeInTheDocument();
    });

    it('asks an admin for a provider only when none is ready', async () => {
      const { unmount } = firstRunAs(true, false);
      expect(await screen.findByText(/AI models/i)).toBeInTheDocument();
      unmount();

      firstRunAs(true, true);
      await screen.findByRole('button', { name: /connect/i });
      expect(screen.queryByText(/AI models/i)).not.toBeInTheDocument();
    });
  });
});
