'use client';

import * as Popover from '@radix-ui/react-popover';
import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useCallback, useEffect, useMemo, useState } from 'react';
import { toast } from 'sonner';
import { BoardSkeleton, KanbanBoard } from '@/components/tasks/kanban-board';
import { type QuickTaskData, QuickTaskModal } from '@/components/tasks/quick-task-modal';
import { TaskListMobile } from '@/components/tasks/task-list-mobile';
import { Button } from '@/components/ui/button';
import { useKeyboardShortcuts } from '@/components/ui/command-palette';
import { ErrorState, TasksEmptyState } from '@/components/ui/empty-state';
import { Input } from '@/components/ui/input';
import { TagChip } from '@/components/ui/toggle';
import type { TaskStatus } from '@/lib/api';
import { useCreateEntity, useEpics, useProjects, useTasks, useTaskUpdateStatus } from '@/lib/hooks';
import { useProjectFilters, useRevealProject } from '@/lib/project-context';

function TasksPageContent() {
  const router = useRouter();
  const searchParams = useSearchParams();

  // Project filtering is handled by global context (header selector)
  const projectFilters = useProjectFilters();
  const revealProject = useRevealProject();
  const tagFilter = searchParams.get('tag') || undefined;

  // State for modals and search
  const [isQuickTaskOpen, setIsQuickTaskOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [tagMenuOpen, setTagMenuOpen] = useState(false);
  const [tagSearch, setTagSearch] = useState('');

  const { data: tasksData, isLoading, error } = useTasks({ project_ids: projectFilters });
  const { data: projectsData } = useProjects();
  const { data: epicsData } = useEpics();
  const updateStatus = useTaskUpdateStatus();
  const createEntity = useCreateEntity();

  const projects = projectsData?.entities ?? [];
  const allTasks = tasksData?.entities ?? [];
  const epics = (epicsData?.entities ?? []).map(e => ({
    id: e.id,
    name: e.name,
    projectId: e.metadata?.project_id as string | undefined,
  }));

  // Extract all unique tags from tasks
  const allTags = useMemo(() => {
    const tagSet = new Set<string>();
    for (const task of allTasks) {
      const tags = (task.metadata.tags as string[]) ?? [];
      for (const tag of tags) {
        tagSet.add(tag);
      }
    }
    return Array.from(tagSet).sort();
  }, [allTasks]);

  // Tags shown inside the filter menu, narrowed by the menu's search box
  const filteredTags = useMemo(() => {
    const query = tagSearch.trim().toLowerCase();
    if (!query) return allTags;
    return allTags.filter(tag => tag.toLowerCase().includes(query));
  }, [allTags, tagSearch]);

  // Filter tasks by tag and search query
  const tasks = useMemo(() => {
    let filtered = allTasks;

    // Filter by tag
    if (tagFilter) {
      filtered = filtered.filter(task => {
        const tags = (task.metadata.tags as string[]) ?? [];
        return tags.includes(tagFilter);
      });
    }

    // Filter by search query (name, description, feature)
    if (searchQuery.trim()) {
      const query = searchQuery.toLowerCase();
      filtered = filtered.filter(task => {
        const name = task.name?.toLowerCase() ?? '';
        const description = task.description?.toLowerCase() ?? '';
        const feature = ((task.metadata.feature as string) ?? '').toLowerCase();
        return name.includes(query) || description.includes(query) || feature.includes(query);
      });
    }

    return filtered;
  }, [allTasks, tagFilter, searchQuery]);

  // Keyboard shortcuts
  useKeyboardShortcuts({
    onCreateTask: () => setIsQuickTaskOpen(true),
  });

  // The omnibox's "New task" command lands here as /tasks?new=1: open the
  // quick-create modal and drop the flag so a refresh does not reopen it.
  const wantsNewTask = searchParams.get('new') === '1';
  useEffect(() => {
    if (!wantsNewTask) return;
    setIsQuickTaskOpen(true);
    const params = new URLSearchParams(searchParams);
    params.delete('new');
    const query = params.toString();
    router.replace(query ? `/tasks?${query}` : '/tasks');
  }, [wantsNewTask, router, searchParams]);

  const handleTagFilter = useCallback(
    (tag: string | null) => {
      const params = new URLSearchParams(searchParams);
      if (tag) {
        params.set('tag', tag);
      } else {
        params.delete('tag');
      }
      router.push(`/tasks?${params.toString()}`);
    },
    [router, searchParams]
  );

  const handleStatusChange = useCallback(
    async (taskId: string, newStatus: TaskStatus) => {
      try {
        await updateStatus.mutateAsync({ id: taskId, status: newStatus });
      } catch (_err) {
        toast.error('Failed to update task status');
      }
    },
    [updateStatus]
  );

  const handleCreateTask = useCallback(
    async (task: QuickTaskData) => {
      try {
        await createEntity.mutateAsync({
          name: task.title,
          description: task.description,
          entity_type: 'task',
          metadata: {
            status: 'todo',
            priority: task.priority,
            project_id: task.projectId,
            epic_id: task.epicId,
            feature: task.feature,
            assignees: task.assignees,
            due_date: task.dueDate,
            estimated_hours: task.estimatedHours,
          },
        });
        setIsQuickTaskOpen(false);
        // A task created in a project outside the current filter would drop
        // out of this list the moment it lands, so that project joins the
        // selection and the toast says why the filter changed.
        if (revealProject(task.projectId)) {
          const projectName =
            projects.find(project => project.id === task.projectId)?.name ?? 'Its project';
          toast.success('Task created', {
            description: `${projectName} was added to the project filter so the new task stays in view.`,
          });
        } else {
          toast.success('Task created');
        }
      } catch (_err) {
        toast.error('Failed to create task');
      }
    },
    [createEntity, projects, revealProject]
  );

  const projectOptions = projects.map(({ id, name }) => ({ id, name }));
  const openCount = tasks.filter(task => task.metadata.status !== 'done').length;
  const filtered = Boolean(tagFilter || searchQuery.trim());

  return (
    <div>
      <div className="mb-8 flex flex-wrap items-end justify-between gap-x-10 gap-y-5">
        <h1 className="text-display">
          {isLoading ? 'tasks' : openCount === 0 ? 'all done.' : `${openCount} to go.`}
        </h1>

        <div className="flex w-full gap-1 md:w-auto">
          <div className="min-w-0 flex-1 md:w-64 md:flex-none">
            <Input
              type="search"
              value={searchQuery}
              onChange={e => setSearchQuery(e.target.value)}
              placeholder="filter these"
              aria-label="Filter these tasks"
            />
          </div>
          {allTags.length > 0 && (
            <Popover.Root open={tagMenuOpen} onOpenChange={setTagMenuOpen}>
              <Popover.Trigger
                className={`flex min-h-11 max-w-52 items-center px-4.5 font-semibold transition-colors duration-100 ${
                  tagFilter
                    ? 'bg-fill-magenta text-fill-ink hover:bg-fill-magenta-bright'
                    : 'bg-sc-bg-elevated hover:bg-sc-bg-surface'
                }`}
              >
                <span className="truncate">{tagFilter ?? 'tags'}</span>
              </Popover.Trigger>
              <Popover.Portal>
                <Popover.Content
                  align="end"
                  sideOffset={4}
                  className="z-50 w-80 max-w-[calc(100vw-2rem)] bg-sc-bg-surface p-4"
                >
                  <Input
                    value={tagSearch}
                    onChange={e => setTagSearch(e.target.value)}
                    placeholder="find a tag"
                    aria-label="Find a tag"
                  />
                  <div className="mt-3 flex max-h-64 flex-wrap gap-1 overflow-y-auto">
                    {filteredTags.length === 0 ? (
                      <p className="text-sc-fg-muted">no tag matches that.</p>
                    ) : (
                      filteredTags.map(tag => (
                        <TagChip
                          key={tag}
                          tag={tag}
                          active={tagFilter === tag}
                          onClick={() => {
                            handleTagFilter(tagFilter === tag ? null : tag);
                            setTagMenuOpen(false);
                            setTagSearch('');
                          }}
                        />
                      ))
                    )}
                  </div>
                </Popover.Content>
              </Popover.Portal>
            </Popover.Root>
          )}
        </div>
      </div>

      {error ? (
        <ErrorState
          title="Failed to load tasks"
          message={error instanceof Error ? error.message : 'Unknown error'}
        />
      ) : tasks.length === 0 && !isLoading ? (
        filtered ? (
          <div className="bg-sc-bg-elevated px-6.5 py-10">
            <p className="text-2xl font-bold font-wide">nothing matches that.</p>
            <Button
              variant="secondary"
              className="mt-4"
              onClick={() => {
                setSearchQuery('');
                if (tagFilter) handleTagFilter(null);
              }}
            >
              show every task
            </Button>
          </div>
        ) : (
          <TasksEmptyState onCreateTask={() => setIsQuickTaskOpen(true)} />
        )
      ) : (
        <>
          <div className="md:hidden">
            {isLoading ? (
              <BoardSkeleton />
            ) : (
              <TaskListMobile tasks={tasks} projects={projectOptions} />
            )}
          </div>
          <div className="hidden md:block">
            <KanbanBoard
              tasks={tasks}
              projects={projectOptions}
              isLoading={isLoading}
              onStatusChange={handleStatusChange}
            />
          </div>
        </>
      )}

      {/* Update status indicator */}
      {updateStatus.isPending && (
        <div
          role="status"
          className="fixed right-4 bottom-4 bg-sc-bg-surface px-5 py-3 font-semibold"
        >
          saving…
        </div>
      )}

      {/* Quick Task Modal */}
      <QuickTaskModal
        isOpen={isQuickTaskOpen}
        onClose={() => setIsQuickTaskOpen(false)}
        onSubmit={handleCreateTask}
        projects={projectOptions}
        epics={epics}
        defaultProjectId={projectFilters?.length === 1 ? projectFilters[0] : undefined}
        isSubmitting={createEntity.isPending}
      />
    </div>
  );
}

export default function TasksPage() {
  return (
    <Suspense fallback={<BoardSkeleton />}>
      <TasksPageContent />
    </Suspense>
  );
}
