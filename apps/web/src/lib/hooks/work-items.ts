'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { RequestOptions } from '../api/transport';
import type {
  CreateNoteRequest,
  EpicStatus,
  ExploreList,
  ListPage,
  OrgMetricsResponse,
  ProjectDefaultMemoryScope,
  ProjectMetricsResponse,
  ProjectRole,
  ProjectSummariesResponse,
  TaskListResponse,
  TaskStatus,
  TaskSummary,
} from '../api/work-items';
import {
  epicsApi,
  LEGACY_LIST_PAGE_SIZE,
  LIST_PAGE_SIZE,
  metricsApi,
  projectsApi,
  tasksApi,
} from '../api/work-items';
import { TIMING } from '../constants/app';
import { queryKeys } from './query-keys';

export function useTasks(
  params?: {
    project?: string;
    project_ids?: string[];
    status?: TaskStatus;
  },
  options?: { enabled?: boolean; initialData?: TaskListResponse }
) {
  const normalized =
    params && (params.project || params.project_ids?.length || params.status)
      ? {
          ...(params.project ? { project: params.project } : {}),
          ...(params.project_ids?.length ? { project_ids: [...params.project_ids] } : {}),
          ...(params.status ? { status: params.status } : {}),
        }
      : undefined;

  return useQuery({
    queryKey: queryKeys.tasks.list(normalized),
    queryFn: ({ signal }) => fetchAllTasks(normalized, { signal }),
    enabled: options?.enabled ?? true,
    initialData: options?.initialData,
  });
}

/** Hard stop so a runaway has_more can never loop forever. */
const MAX_LIST_PAGES = 25;

/** The server rejected the page size itself (an API still on the 200-row cap). */
function pageSizeRejected(error: unknown): boolean {
  return error instanceof Error && error.message.includes('"body.limit"');
}

/**
 * Page through the explore list until the server reports no more rows.
 * The board, the epic page and the project views count and group rows
 * themselves, so a single capped page would silently drop everything past
 * the newest rows and show wrong totals. An older API that still
 * caps pages at 200 rejects the first request; the pager drops to that page
 * size instead of leaving the board empty during a rolling upgrade.
 *
 * The explore list filters some rows after its database window, so a page
 * can come back short or empty while the server still reports more. A
 * server that pages by database window says where the next window starts
 * (`next_offset`); an older one counts visible rows, so an empty page
 * advances by the page size rather than stopping. The page cap is what
 * terminates the loop. When the cap is what ends it, the response says so
 * instead of claiming the set is complete.
 */
async function fetchEveryPage<Row>(
  fetchPage: (page: ListPage) => Promise<ExploreList<Row>>
): Promise<ExploreList<Row>> {
  const entities: Row[] = [];
  let response: ExploreList<Row> | undefined;
  let pageSize = LIST_PAGE_SIZE;
  let offset = 0;
  let truncated = false;
  for (let page = 0; page < MAX_LIST_PAGES; page++) {
    try {
      response = await fetchPage({ limit: pageSize, offset });
    } catch (error) {
      if (pageSize !== LEGACY_LIST_PAGE_SIZE && pageSizeRejected(error)) {
        pageSize = LEGACY_LIST_PAGE_SIZE;
        page -= 1;
        continue;
      }
      throw error;
    }
    entities.push(...response.entities);
    offset = response.next_offset ?? offset + (response.entities.length || pageSize);
    if (!response.has_more) break;
    truncated = page === MAX_LIST_PAGES - 1;
  }
  return {
    mode: response?.mode ?? 'list',
    filters: response?.filters ?? {},
    entities,
    total: entities.length,
    actual_total: response?.actual_total ?? entities.length,
    has_more: truncated,
  };
}

export function fetchAllTasks(
  params?: Parameters<typeof tasksApi.list>[0],
  options?: RequestOptions
): Promise<TaskListResponse> {
  return fetchEveryPage(page => tasksApi.list(params, page, options));
}

export function useTask(id: string) {
  return useQuery({
    queryKey: queryKeys.tasks.detail(id),
    queryFn: ({ signal }) => tasksApi.get(id, { signal }),
    enabled: !!id,
  });
}

export function useTaskUpdateStatus() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ id, status }: { id: string; status: TaskStatus }) =>
      tasksApi.updateStatus(id, status),
    onSuccess: (_data, { id }) => {
      queryClient.invalidateQueries({ queryKey: queryKeys.tasks.detail(id) });
      queryClient.invalidateQueries({ queryKey: queryKeys.tasks.all });
      queryClient.invalidateQueries({ queryKey: queryKeys.epics.all });
      queryClient.invalidateQueries({ queryKey: queryKeys.entities.detail(id) });
      queryClient.invalidateQueries({ queryKey: ['metrics'] });
    },
  });
}

// =============================================================================
// Task Notes Hooks
// =============================================================================

export function useTaskNotes(taskId: string, options?: { enabled?: boolean }) {
  return useQuery({
    queryKey: queryKeys.tasks.notes(taskId),
    queryFn: ({ signal }) => tasksApi.notes.list(taskId, undefined, { signal }),
    enabled: (options?.enabled ?? true) && !!taskId,
  });
}

export function useAddTaskNote() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ taskId, data }: { taskId: string; data: CreateNoteRequest }) =>
      tasksApi.notes.create(taskId, data),
    onSuccess: (_data, { taskId }) => {
      queryClient.invalidateQueries({ queryKey: queryKeys.tasks.notes(taskId) });
    },
  });
}

// =============================================================================
// Project Hooks
// =============================================================================

function isArchivedProject(project: TaskSummary): boolean {
  return project.metadata?.status === 'archived';
}

function withoutArchivedProjects(data: TaskListResponse): TaskListResponse {
  const entities = data.entities.filter(project => !isArchivedProject(project));
  return { ...data, entities, total: entities.length };
}

/**
 * The project list, shared by every consumer.
 *
 * One query holds every project the viewer can see, archived ones included,
 * and a view that hides archived projects filters it in `select`. The
 * context provider (archived included) and the header selector (archived
 * hidden) used to hold two keys and issued two explore calls per tab, both
 * refetched on every project event. `initialData` must therefore be the
 * full list, which is what the server render fetches.
 */
export function useProjects(
  options?: { includeArchived?: boolean; enabled?: boolean },
  initialData?: TaskListResponse
) {
  const includeArchived = options?.includeArchived ?? false;
  return useQuery({
    queryKey: queryKeys.projects.list(),
    queryFn: ({ signal }) =>
      fetchEveryPage(page => projectsApi.list({ includeArchived: true, signal }, page)),
    enabled: options?.enabled ?? true,
    staleTime: TIMING.STALE_TIME,
    initialData,
    select: includeArchived ? undefined : withoutArchivedProjects,
  });
}

export function useProjectMembers(projectId: string, options?: { enabled?: boolean }) {
  return useQuery({
    queryKey: queryKeys.projects.members(projectId),
    queryFn: () => projectsApi.members.list(projectId),
    enabled: options?.enabled ?? !!projectId,
    retry: false,
    staleTime: TIMING.STALE_TIME,
  });
}

export function useUpdateProjectMemberRole() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({
      projectId,
      userId,
      role,
    }: {
      projectId: string;
      userId: string;
      role: ProjectRole;
    }) => projectsApi.members.updateRole(projectId, userId, role),
    onSuccess: (_data, variables) => {
      queryClient.invalidateQueries({ queryKey: queryKeys.projects.members(variables.projectId) });
    },
  });
}

export function useProjectSettings(projectId: string) {
  return useQuery({
    queryKey: queryKeys.projects.settings(projectId),
    queryFn: () => projectsApi.settings.get(projectId),
    enabled: !!projectId,
    retry: false,
    staleTime: TIMING.STALE_TIME,
  });
}

export function useUpdateProjectSettings() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({
      projectId,
      defaultMemoryScope,
    }: {
      projectId: string;
      defaultMemoryScope: ProjectDefaultMemoryScope;
    }) => projectsApi.settings.update(projectId, defaultMemoryScope),
    onSuccess: (data, variables) => {
      queryClient.setQueryData(queryKeys.projects.settings(variables.projectId), data);
    },
  });
}

export function useRemoveProjectMember() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ projectId, userId }: { projectId: string; userId: string }) =>
      projectsApi.members.remove(projectId, userId),
    onSuccess: (_data, variables) => {
      queryClient.invalidateQueries({ queryKey: queryKeys.projects.members(variables.projectId) });
    },
  });
}

// =============================================================================
// Epic Hooks
// =============================================================================

export function useEpics(params?: {
  project?: string;
  project_ids?: string[];
  status?: EpicStatus;
}) {
  const normalized =
    params && (params.project || params.project_ids?.length || params.status)
      ? {
          ...(params.project ? { project: params.project } : {}),
          ...(params.project_ids?.length ? { project_ids: [...params.project_ids] } : {}),
          ...(params.status ? { status: params.status } : {}),
        }
      : undefined;

  return useQuery({
    queryKey: queryKeys.epics.list(normalized),
    queryFn: ({ signal }) => fetchEveryPage(page => epicsApi.list(normalized, page, { signal })),
    staleTime: TIMING.STALE_TIME,
  });
}

export function useEpic(id: string) {
  return useQuery({
    queryKey: queryKeys.epics.detail(id),
    queryFn: ({ signal }) => epicsApi.get(id, { signal }),
    enabled: !!id,
    staleTime: TIMING.STALE_TIME,
  });
}

export function useEpicTasks(epicId: string) {
  return useQuery({
    queryKey: queryKeys.epics.tasks(epicId),
    queryFn: ({ signal }) => fetchAllTasks({ epic: epicId }, { signal }),
    enabled: !!epicId,
    staleTime: TIMING.STALE_TIME,
  });
}

/**
 * Fetch org-level metrics (aggregated across all projects).
 */
export function useOrgMetrics(initialData?: OrgMetricsResponse) {
  return useQuery({
    queryKey: queryKeys.metrics.org,
    queryFn: ({ signal }) => metricsApi.org({ signal }),
    initialData,
    staleTime: TIMING.STALE_TIME,
  });
}

/** Fetch lean project summaries for the projects page. */
export function useProjectSummaries(initialData?: ProjectSummariesResponse) {
  return useQuery({
    queryKey: queryKeys.metrics.projectsSummary,
    queryFn: ({ signal }) => metricsApi.projectsSummary({ signal }),
    initialData,
    staleTime: TIMING.STALE_TIME,
  });
}

/**
 * Fetch project-level metrics.
 */
export function useProjectMetrics(projectId: string, initialData?: ProjectMetricsResponse) {
  return useQuery({
    queryKey: queryKeys.metrics.project(projectId),
    queryFn: ({ signal }) => metricsApi.project(projectId, { signal }),
    initialData,
    enabled: Boolean(projectId),
    staleTime: TIMING.STALE_TIME,
  });
}
