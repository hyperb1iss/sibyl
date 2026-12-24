import { StatusStrip } from '@/components/tasks/status-bar';
import { StatusHex } from '@/components/ui/kind-hex';
import { TASK_STATUS_CONFIG } from '@/lib/constants/tasks';
import { type ProjectItem, projectIconLabel, projectLine, projectState } from './project-state';

function Row({
  item,
  selected,
  href,
  onOpen,
}: {
  item: ProjectItem;
  selected: boolean;
  href: string;
  onOpen: () => void;
}) {
  const { project, stats } = item;
  const { status } = projectState(item);
  const fill = TASK_STATUS_CONFIG[status].bgClass;
  const iconLabel = projectIconLabel(item);

  return (
    <a
      id={`project-${project.id}`}
      href={href}
      aria-current={selected || undefined}
      onClick={event => {
        // Leave new tabs and windows to the browser.
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        onOpen();
      }}
      className={`flex items-center gap-4.5 px-5 py-4 -outline-offset-3 transition-colors duration-100 ${
        selected
          ? `${fill} max-lg:bg-sc-bg-elevated max-lg:text-sc-fg-primary`
          : 'bg-sc-bg-elevated hover:bg-sc-bg-surface'
      }`}
    >
      <StatusHex
        status={status}
        word={iconLabel}
        labelled={iconLabel !== undefined}
        onFill={selected && 'lg'}
      />
      <span className="min-w-0 flex-1">
        <span
          title={project.name}
          className="line-clamp-2 text-xl leading-tight font-semibold font-wide break-words"
        >
          {project.name}
        </span>
        <span className={`block ${selected ? 'max-lg:text-sc-fg-muted' : 'text-sc-fg-muted'}`}>
          {projectLine(item)}
        </span>
        {stats.total > 0 && (
          <StatusStrip counts={stats.counts} className={`mt-2 ${selected ? 'lg:hidden' : ''}`} />
        )}
      </span>
    </a>
  );
}

/** Every project, each led by where it stands. */
export function ProjectList({
  items,
  selectedId,
  hrefFor,
  onOpen,
}: {
  items: ProjectItem[];
  selectedId: string | undefined;
  hrefFor: (id: string) => string;
  onOpen: (id: string) => void;
}) {
  return items.map(item => (
    <Row
      key={item.project.id}
      item={item}
      selected={item.project.id === selectedId}
      href={hrefFor(item.project.id)}
      onOpen={() => onOpen(item.project.id)}
    />
  ));
}
