import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ProjectSummariesResponse, TaskListResponse } from '@/lib/api';
import { projectFilterTarget, render, screen, userEvent, within } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useDeleteEntity: vi.fn(),
  useCreateEntity: vi.fn(),
  useEntities: vi.fn(),
  useEntity: vi.fn(),
  useMe: vi.fn(),
  useProjectMembers: vi.fn(),
  useProjectMetrics: vi.fn(),
  useProjectSettings: vi.fn(),
  useProjectSummaries: vi.fn(),
  useProjects: vi.fn(),
  useRemoveProjectMember: vi.fn(),
  useTasks: vi.fn(),
  useUpdateEntity: vi.fn(),
  useUpdateProjectMemberRole: vi.fn(),
  useUpdateProjectSettings: vi.fn(),
}));

const navigation = vi.hoisted(() => ({
  push: vi.fn(),
  searchParams: '',
}));

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: navigation.push }),
  usePathname: () => '/projects',
  useSearchParams: () => new URLSearchParams(navigation.searchParams),
}));

vi.mock('@/lib/hooks', () => hooks);
vi.mock('@/lib/hooks/activity', () => ({ useTeamActivity: () => ({ data: undefined }) }));

import { ProjectsContent } from './projects-content';

describe('ProjectsContent', () => {
  const initialProjects: TaskListResponse = {
    mode: 'list',
    entities: [
      {
        id: 'proj-a',
        type: 'project',
        name: 'Alpha',
        description: 'First project',
        metadata: {},
      },
      {
        id: 'proj-b',
        type: 'project',
        name: 'Beta',
        description: 'Second project',
        metadata: {},
      },
    ],
    total: 2,
    filters: {},
  };

  const initialProjectSummaries: ProjectSummariesResponse = {
    projects_summary: [
      {
        id: 'proj-a',
        name: 'Alpha',
        total: 2,
        completed: 1,
        doing: 1,
        blocked: 0,
        review: 0,
        todo: 0,
        backlog: 0,
        critical: 0,
        high: 0,
        overdue: 0,
        completion_rate: 50,
      },
      {
        id: 'proj-b',
        name: 'Beta',
        total: 3,
        completed: 1,
        doing: 0,
        blocked: 1,
        review: 1,
        todo: 0,
        backlog: 0,
        critical: 1,
        high: 0,
        overdue: 0,
        completion_rate: 33.3,
      },
    ],
  };

  beforeEach(() => {
    navigation.push.mockReset();
    navigation.searchParams = '';
    hooks.useDeleteEntity.mockReturnValue({ mutateAsync: vi.fn(), isPending: false });
    hooks.useCreateEntity.mockReturnValue({ mutateAsync: vi.fn() });
    hooks.useEntities.mockReturnValue({ data: undefined });
    hooks.useEntity.mockImplementation((id: string) => ({ data: { id, description: '' } }));
    hooks.useMe.mockReturnValue({ data: undefined });
    hooks.useProjectMembers.mockReturnValue({ data: { members: [] } });
    hooks.useProjectMetrics.mockReturnValue({ data: undefined });
    hooks.useProjectSummaries.mockReturnValue({
      data: initialProjectSummaries,
      isLoading: false,
    });
    hooks.useProjects.mockReturnValue({
      data: initialProjects,
      isLoading: false,
      error: null,
    });
    hooks.useRemoveProjectMember.mockReturnValue({ mutateAsync: vi.fn() });
    hooks.useTasks.mockReturnValue({ data: { entities: [] }, isLoading: false });
    hooks.useUpdateEntity.mockReturnValue({ mutateAsync: vi.fn() });
    hooks.useUpdateProjectMemberRole.mockReturnValue({ mutateAsync: vi.fn() });
    hooks.useProjectSettings.mockReturnValue({
      data: { project_id: 'proj-a', default_memory_scope: 'private', can_manage: false },
      isLoading: false,
      isError: false,
    });
    hooks.useUpdateProjectSettings.mockReturnValue({ mutateAsync: vi.fn(), isPending: false });
  });

  it('counts the work from lean project summaries', () => {
    render(
      <ProjectsContent
        initialProjects={initialProjects}
        initialProjectSummaries={initialProjectSummaries}
      />
    );

    expect(hooks.useProjectSummaries).toHaveBeenCalledWith(initialProjectSummaries);
    const list = within(screen.getByRole('navigation', { name: 'Projects' }));
    expect(list.getByRole('link', { name: /^moving\s*Alpha\s*one to go$/ })).toBeInTheDocument();
    expect(
      list.getByRole('link', { name: /^ready for review\s*Beta\s*two to go, one waiting$/ })
    ).toBeInTheDocument();
  });

  it('says where an open project stands, once', () => {
    navigation.searchParams = 'id=proj-a';
    const content = () => (
      <ProjectsContent
        initialProjects={initialProjects}
        initialProjectSummaries={initialProjectSummaries}
      />
    );
    const { rerender } = render(content());
    const article = () => within(screen.getByRole('article'));
    const list = () => within(screen.getByRole('navigation', { name: 'Projects' }));
    expect(article().getByRole('img', { name: 'moving' })).toBeInTheDocument();
    expect(article().getByText('one to go')).toBeInTheDocument();

    hooks.useProjectSummaries.mockReturnValue({
      data: { projects_summary: [] },
      isLoading: false,
    });
    rerender(content());
    expect(article().getByText('no tasks yet')).toBeInTheDocument();
    expect(article().queryByRole('img', { name: 'no tasks yet' })).not.toBeInTheDocument();
    expect(list().getByRole('link', { name: /^Alpha\s*no tasks yet$/ })).toBeInTheDocument();
  });

  it('opens on the busiest project when the link names none', () => {
    render(
      <ProjectsContent
        initialProjects={initialProjects}
        initialProjectSummaries={initialProjectSummaries}
      />
    );

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('two projects moving.');
    expect(screen.getByRole('heading', { level: 2, name: 'Beta' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Alpha' })).not.toBeInTheDocument();
  });

  it('opens the project a link names', () => {
    navigation.searchParams = 'id=proj-a';

    render(
      <ProjectsContent
        initialProjects={initialProjects}
        initialProjectSummaries={initialProjectSummaries}
      />
    );

    expect(screen.getByRole('heading', { level: 2, name: 'Alpha' })).toBeInTheDocument();
  });

  it('scopes the project task links to the selected project', () => {
    navigation.searchParams = 'id=proj-a';
    hooks.useTasks.mockReturnValue({
      data: {
        entities: Array.from({ length: 6 }, (_, index) => ({
          id: `task-${index}`,
          type: 'task',
          name: `Active task ${index}`,
          metadata: { status: 'doing' },
        })),
      },
      isLoading: false,
    });

    render(
      <ProjectsContent
        initialProjects={initialProjects}
        initialProjectSummaries={initialProjectSummaries}
      />
    );

    for (const link of [
      screen.getByRole('link', { name: 'open the board' }),
      screen.getByRole('link', { name: 'all six on the board' }),
    ]) {
      expect(projectFilterTarget(link.getAttribute('href'))).toEqual({
        pathname: '/tasks',
        projects: ['proj-a'],
      });
    }
  });

  it('scopes the empty project add task link to the selected project', () => {
    navigation.searchParams = 'id=proj-a';
    hooks.useProjectSummaries.mockReturnValue({
      data: { projects_summary: [] },
      isLoading: false,
    });

    render(
      <ProjectsContent
        initialProjects={initialProjects}
        initialProjectSummaries={initialProjectSummaries}
      />
    );

    const link = screen.getByRole('link', { name: 'add a task' });
    expect(projectFilterTarget(link.getAttribute('href'))).toEqual({
      pathname: '/tasks',
      projects: ['proj-a'],
    });
  });

  it('shows memory sharing read-only to people who cannot manage the project', () => {
    navigation.searchParams = 'id=proj-a';

    render(
      <ProjectsContent
        initialProjects={initialProjects}
        initialProjectSummaries={initialProjectSummaries}
      />
    );

    expect(screen.getByRole('heading', { name: 'new memories' })).toBeInTheDocument();
    expect(screen.getByText('private')).toBeInTheDocument();
    expect(
      screen.queryByRole('combobox', { name: 'Who sees new memories' })
    ).not.toBeInTheDocument();
  });

  it('lets a project manager share new memories with the project', async () => {
    navigation.searchParams = 'id=proj-a';
    const mutateAsync = vi.fn().mockResolvedValue({
      project_id: 'proj-a',
      default_memory_scope: 'project',
      can_manage: true,
    });
    hooks.useProjectSettings.mockReturnValue({
      data: { project_id: 'proj-a', default_memory_scope: 'private', can_manage: true },
      isLoading: false,
      isError: false,
    });
    hooks.useUpdateProjectSettings.mockReturnValue({ mutateAsync, isPending: false });
    const user = userEvent.setup();

    render(
      <ProjectsContent
        initialProjects={initialProjects}
        initialProjectSummaries={initialProjectSummaries}
      />
    );

    await user.click(screen.getByRole('combobox', { name: 'Who sees new memories' }));
    await user.click(
      within(await screen.findByRole('listbox')).getByRole('option', {
        name: 'shared with the project',
      })
    );

    expect(mutateAsync).toHaveBeenCalledWith({
      projectId: 'proj-a',
      defaultMemoryScope: 'project',
    });
  });

  it('says what goes with a project before deleting it', async () => {
    navigation.searchParams = 'id=proj-a';
    const user = userEvent.setup();
    render(
      <ProjectsContent
        initialProjects={initialProjects}
        initialProjectSummaries={initialProjectSummaries}
      />
    );

    await user.click(screen.getByRole('button', { name: 'edit' }));
    await user.click(screen.getByRole('button', { name: 'delete it' }));

    expect(screen.getByRole('dialog')).toHaveTextContent(
      "Its two tasks, epics and memories leave the graph with it, and that can't be undone. The notes its memories were saved from stay, and agents can still recall those. To keep everything, archive the project instead."
    );
  });

  it('edits the whole description, not the short one the list carries', async () => {
    navigation.searchParams = 'id=proj-a';
    const whole = `First project. ${'It goes on. '.repeat(30)}`;
    hooks.useEntity.mockReturnValue({ data: undefined });
    const content = () => (
      <ProjectsContent
        initialProjects={initialProjects}
        initialProjectSummaries={initialProjectSummaries}
      />
    );
    const { user, rerender } = render(content());
    expect(screen.getByRole('button', { name: 'edit' })).toBeDisabled();

    hooks.useEntity.mockReturnValue({ data: { id: 'proj-a', description: whole } });
    rerender(content());
    await user.click(screen.getByRole('button', { name: 'edit' }));
    expect(screen.getByDisplayValue(whole.trim(), { exact: false })).toBeInTheDocument();
  });
});
