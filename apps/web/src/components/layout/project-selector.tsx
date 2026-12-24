'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Check, ChevronDown, Plus } from '@/components/ui/icons';
import { useProjects } from '@/lib/hooks/work-items';
import { useProjectContext } from '@/lib/project-context';

/**
 * Global project context selector.
 * Shown in header, controls which projects are visible across the app.
 */
export function ProjectSelector() {
  const { selectedProjects, isAll, toggleProject, clearProjects, selectProject, contextEnabled } =
    useProjectContext();
  const { data: projectsData } = useProjects({ enabled: contextEnabled });

  // Sort projects by recency (prefer last_activity_at, fall back to updated_at)
  const projects = [...(projectsData?.entities ?? [])].sort((a, b) => {
    const aActivity = a.metadata?.last_activity_at || a.metadata?.updated_at;
    const bActivity = b.metadata?.last_activity_at || b.metadata?.updated_at;
    const aTime = aActivity ? new Date(aActivity as string).getTime() : 0;
    const bTime = bActivity ? new Date(bActivity as string).getTime() : 0;
    return bTime - aTime;
  });

  const [isOpen, setIsOpen] = useState(false);
  const dropdownRef = useRef<HTMLDivElement>(null);

  // Close on outside click
  useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      if (dropdownRef.current && !dropdownRef.current.contains(event.target as Node)) {
        setIsOpen(false);
      }
    }
    if (isOpen) {
      document.addEventListener('mousedown', handleClickOutside);
      return () => document.removeEventListener('mousedown', handleClickOutside);
    }
  }, [isOpen]);

  // Close on escape
  useEffect(() => {
    function handleEscape(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        // This press closed the menu, and is not for the page behind it.
        event.preventDefault();
        setIsOpen(false);
      }
    }
    if (isOpen) {
      document.addEventListener('keydown', handleEscape);
      return () => document.removeEventListener('keydown', handleEscape);
    }
  }, [isOpen]);

  // Get display text and count separately to prevent layout shift
  const displayInfo = useMemo(() => {
    if (isAll || selectedProjects.length === 0) {
      return { name: 'All projects', count: 0 };
    }
    const firstProject = projects.find(p => p.id === selectedProjects[0]);
    const firstName = firstProject?.name ?? 'Project';
    return { name: firstName, count: selectedProjects.length - 1 };
  }, [isAll, selectedProjects, projects]);

  // Handle single click (quick switch to single project)
  const handleQuickSelect = useCallback(
    (projectId: string) => {
      selectProject(projectId);
      setIsOpen(false);
    },
    [selectProject]
  );

  // Don't show on cross-project pages
  if (!contextEnabled) {
    return null;
  }

  return (
    <div ref={dropdownRef} className="relative min-w-0 flex-1 sm:flex-none">
      <button
        type="button"
        onClick={() => setIsOpen(!isOpen)}
        aria-haspopup="true"
        aria-expanded={isOpen}
        className={`flex h-13 w-full items-center gap-2.5 px-4.5 font-semibold transition-colors duration-100 hover:bg-sc-bg-surface sm:w-56 ${isOpen ? 'bg-sc-bg-surface' : 'bg-sc-bg-elevated'}`}
      >
        <span className="flex-1 truncate text-left">{displayInfo.name}</span>
        {displayInfo.count > 0 && (
          <span className="shrink-0 text-sc-fg-muted">+{displayInfo.count}</span>
        )}
        <ChevronDown
          width={18}
          height={18}
          aria-hidden="true"
          className={`shrink-0 transition-transform duration-150 ${isOpen ? 'rotate-180' : ''}`}
        />
      </button>

      {isOpen && (
        <div className="absolute top-full right-0 z-50 mt-1 w-80 max-w-[calc(100vw-2rem)] animate-fade-in bg-sc-bg-surface">
          <button
            type="button"
            onClick={() => {
              clearProjects();
              setIsOpen(false);
            }}
            className={`flex min-h-12 w-full items-center px-4.5 text-left font-semibold -outline-offset-3 transition-colors duration-100 ${isAll ? 'bg-fill-magenta text-fill-ink' : 'hover:bg-sc-bg-highlight'}`}
          >
            All projects
          </button>

          <div className="max-h-80 overflow-y-auto">
            {projects.length === 0 ? (
              <p className="px-4.5 py-6 text-sc-fg-muted">No projects yet</p>
            ) : (
              projects.map(project => {
                const isSelected = selectedProjects.includes(project.id);
                const taskCount = (project.metadata?.task_count as number) ?? 0;

                return (
                  <div
                    key={project.id}
                    className={`flex min-h-12 items-stretch transition-colors duration-100 ${isSelected ? 'bg-fill-magenta text-fill-ink' : 'hover:bg-sc-bg-highlight'}`}
                  >
                    <button
                      type="button"
                      onClick={() => handleQuickSelect(project.id)}
                      className="flex min-w-0 flex-1 items-center gap-3 pl-4.5 text-left font-medium -outline-offset-3"
                    >
                      <span className="flex-1 truncate">{project.name}</span>
                      {taskCount > 0 && <span className="text-sm">{taskCount} tasks</span>}
                    </button>
                    {/* Add to or drop from the selection without closing the menu */}
                    <button
                      type="button"
                      onClick={() => toggleProject(project.id)}
                      aria-label={
                        isSelected
                          ? `Remove ${project.name} from the selection`
                          : `Add ${project.name} to the selection`
                      }
                      className="flex w-12 shrink-0 items-center justify-center -outline-offset-3 hover:bg-fill-paper hover:text-fill-ink"
                    >
                      {isSelected ? (
                        <Check width={18} height={18} aria-hidden="true" />
                      ) : (
                        <Plus width={18} height={18} aria-hidden="true" />
                      )}
                    </button>
                  </div>
                );
              })
            )}
          </div>
        </div>
      )}
    </div>
  );
}
