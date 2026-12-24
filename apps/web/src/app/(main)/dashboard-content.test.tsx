import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { OrgMetricsResponse, StatsResponse } from '@/lib/api';
import { render, screen, within } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useEntities: vi.fn(),
  useHealth: vi.fn(),
  useMe: vi.fn(),
  useOrgMetrics: vi.fn(),
  useProjects: vi.fn(),
  useSetupStatus: vi.fn(),
  useStats: vi.fn(),
  useTasks: vi.fn(),
  useTeamActivity: vi.fn(),
  useCaptureMemory: vi.fn(),
  useProjectFilters: vi.fn(),
}));

vi.mock('@/lib/hooks', () => hooks);
vi.mock('@/lib/hooks/activity', () => hooks);
vi.mock('@/lib/project-context', () => hooks);
vi.mock('@/components/layout/capture-memory-context', () => hooks);
vi.mock('@/components/dashboard', () => ({
  WelcomeBanner: () => <div data-testid="welcome-banner" />,
  ConnectAgentModal: ({ open }: { open: boolean }) =>
    open ? <div data-testid="connect-modal" /> : null,
}));
// The live strip fetches its own messages; its logic is tested beside it.
vi.mock('@/components/home/live-team', () => ({ LiveTeam: () => null }));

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
    hooks.useTeamActivity.mockReturnValue({ data: undefined });
    hooks.useCaptureMemory.mockReturnValue({ openCaptureMemory });
    hooks.useProjects.mockReturnValue({
      data: {
        entities: [
          { id: 'orders', name: 'Orders' },
          { id: 'mobile', name: 'Mobile' },
        ],
      },
    });
    hooks.useEntities.mockReturnValue({
      data: {
        entities: [
          { id: 'p1', entity_type: 'pattern', name: 'Size every pool', metadata: {} },
          { id: 't1', entity_type: 'task', name: 'Not a memory', metadata: {} },
        ],
      },
    });
    hooks.useTasks.mockImplementation((params: { status: string }) => ({
      data: {
        entities:
          params.status === 'blocked'
            ? [{ id: 'task_1', name: 'Add the constraint', metadata: { project_id: 'orders' } }]
            : [],
      },
    }));
  });

  it('leads with what got done, and links what could use a person', () => {
    render(<DashboardContent initialStats={stats} />);

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('four done this week.');
    expect(screen.getByRole('link', { name: /add the constraint/i })).toHaveAttribute(
      'href',
      '/tasks/task_1'
    );
  });

  it('counts only the projects in view', () => {
    hooks.useProjectFilters.mockReturnValue(['mobile']);
    render(<DashboardContent initialStats={stats} />);

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('two things moving.');
    const open = within(screen.getByRole('list', { name: 'Open work' }));
    expect(open.getAllByRole('link').map(link => link.textContent)).toEqual([
      '2moving',
      '1to review',
      '2up next',
    ]);
  });

  it('shows what was learned, not the work items around it', () => {
    render(<DashboardContent initialStats={stats} />);

    expect(screen.getByRole('link', { name: /size every pool/i })).toHaveAttribute(
      'href',
      '/entities/p1'
    );
    expect(screen.queryByText('Not a memory')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'all 3' })).toHaveAttribute('href', '/memory');
  });

  it('saves a memory from home', async () => {
    const { user } = render(<DashboardContent initialStats={stats} />);

    await user.click(screen.getByRole('button', { name: 'save a memory' }));
    expect(openCaptureMemory).toHaveBeenCalledWith('dashboard');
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
    expect(screen.getByRole('link', { name: 'all of it' })).toBeInTheDocument();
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

  it('says why when the task counts never arrive', () => {
    const body = { error: 'too_large', message: 'Too many tasks to count' };
    hooks.useOrgMetrics.mockReturnValue({ error: new Error(JSON.stringify(body)) });
    render(<DashboardContent initialStats={stats} />);

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      "couldn't count your tasks."
    );
    expect(screen.getByText('Too many tasks to count.')).toBeInTheDocument();
  });

  it("doesn't say nothing was learned when the newest things are all work", () => {
    const task = { id: 't1', entity_type: 'task', name: 'Work', metadata: {} };
    hooks.useEntities.mockReturnValue({ data: { entities: [task], total: 2 } });
    render(<DashboardContent initialStats={stats} />);
    expect(screen.getByText(/^Only tasks and projects lately/)).toBeInTheDocument();
    expect(screen.queryByText(/^Nothing saved here yet/)).toBeNull();
  });
});
