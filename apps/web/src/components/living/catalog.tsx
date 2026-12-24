'use client';

import Link from 'next/link';
import { type ReactNode, useMemo } from 'react';
import { TaskLine } from '@/components/home/task-line';
import { WorkTiles } from '@/components/home/work-tiles';
import { ConversationList } from '@/components/net/net-message';
import { PersonAvatar } from '@/components/team/person-avatar';
import { KindHex } from '@/components/ui/kind-hex';
import type { TaskSummary } from '@/lib/api/work-items';
import { useEntities, useOrgMetrics, useProjects, useSearch, useTasks } from '@/lib/hooks';
import { useTeamActivity } from '@/lib/hooks/activity';
import { useNetFeed } from '@/lib/hooks/net';
import type { Spec } from './surface';

/** In the order a reader wants them: what is moving comes before what has not started. */
const STATUSES = ['doing', 'review', 'blocked', 'todo', 'done'] as const;
const KINDS = ['decision', 'rule', 'procedure', 'error_pattern', 'pattern', 'plan', 'idea', 'note'];

/** Every component a page may use, and what each one takes. */
export const CATALOG: Spec = {
  Stack: { children: { type: 'children', required: true } },
  Columns: { children: { type: 'children', required: true } },
  Note: { text: { type: 'text', max: 600, required: true } },
  Countdown: {
    title: { type: 'text', max: 60, required: true },
    date: { type: 'text', max: 10, required: true },
  },
  WorkCounts: { project: { type: 'text', max: 120 } },
  Progress: {
    title: { type: 'text', max: 60, required: true },
    project: { type: 'text', max: 120, required: true },
  },
  Tasks: {
    title: { type: 'text', max: 60, required: true },
    project: { type: 'text', max: 120 },
    status: { type: 'some', of: STATUSES },
    limit: { type: 'number', min: 1, max: 20 },
  },
  Memories: {
    title: { type: 'text', max: 60, required: true },
    project: { type: 'text', max: 120 },
    kinds: { type: 'some', of: KINDS },
    about: { type: 'text', max: 200 },
    limit: { type: 'number', min: 1, max: 20 },
  },
  Conversation: {
    title: { type: 'text', max: 60, required: true },
    channel: { type: 'text', max: 64, required: true },
    thread: { type: 'text', max: 200 },
  },
  People: {
    title: { type: 'text', max: 60, required: true },
    project: { type: 'text', max: 120 },
    window: { type: 'one', of: ['24h', '7d', '30d'] },
  },
};

/** A project by its ID or its name, the way an agent would write it. */
function useProjectNamed(named: string | undefined) {
  const { data } = useProjects();
  return useMemo(() => {
    const all = data?.entities ?? [];
    const names = new Map(all.map(project => [project.id, project.name]));
    const wanted = named?.toLowerCase();
    const found = all.find(({ id, name }) => id === named || name.toLowerCase() === wanted);
    return {
      names,
      project: found,
      ready: data !== undefined,
      missing: Boolean(named && data && !found),
    };
  }, [data, named]);
}

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="min-w-0">
      <h2 className="mb-3 text-xl font-bold font-wide">{title}</h2>
      {children}
    </section>
  );
}

function Quiet({ children }: { children: ReactNode }) {
  return <p className="bg-sc-bg-elevated px-5 py-5 text-lg text-sc-fg-muted">{children}</p>;
}

const Waiting = () => <div className="h-14 animate-pulse bg-sc-bg-elevated" aria-busy="true" />;
const noProject = (named: string | undefined) => (
  <Quiet>There is no project here called {named}.</Quiet>
);

function WorkCounts({ project: named }: { project?: string }) {
  const { data } = useOrgMetrics();
  const { project, missing } = useProjectNamed(named);
  if (missing) return noProject(named);
  if (!data) return <Waiting />;
  const work = named
    ? data.projects_summary.find(p => p.id === project?.id)
    : data.status_distribution;
  if (!work) return <Waiting />;
  // The tiles alone do not say whose work it is, so a project's name goes on top.
  return (
    <div className="@container min-w-0 [&_ul]:mt-0 [&_ul]:grid [&_ul]:grid-cols-2 @xl:[&_ul]:grid-cols-4">
      {project && <h2 className="mb-4 text-title">{project.name}</h2>}
      <WorkTiles work={work} />
    </div>
  );
}

function Progress({ title, project: named }: { title: string; project: string }) {
  const { data } = useOrgMetrics();
  const { project, missing } = useProjectNamed(named);
  const sums = data?.projects_summary.find(p => p.id === project?.id);
  const share = sums?.total ? sums.completed / sums.total : 0;
  return (
    <Block title={title}>
      {missing ? (
        noProject(named)
      ) : !sums ? (
        <Waiting />
      ) : (
        <div
          role="img"
          aria-label={`${sums.completed} of ${sums.total} done`}
          className="relative flex h-20 items-center bg-sc-bg-elevated"
        >
          <div
            className="absolute inset-y-0 left-0 bg-fill-green"
            style={{ width: `${share * 100}%` }}
          />
          <p className="relative ml-auto px-5 text-3xl font-extrabold font-widest">
            {sums.completed} of {sums.total}
          </p>
        </div>
      )}
    </Block>
  );
}

function Countdown({ title, date }: { title: string; date: string }) {
  const days = Math.ceil((Date.parse(`${date}T00:00:00`) - Date.now()) / 86_400_000);
  return (
    <div className="flex items-center gap-5 bg-fill-magenta px-6 py-5 text-fill-ink">
      <span className="text-6xl leading-none font-extrabold font-widest">
        {Number.isNaN(days) ? '?' : Math.abs(days)}
      </span>
      <span className="text-xl leading-tight font-bold font-wide">
        {Math.abs(days) === 1 ? 'day' : 'days'} {days < 0 ? 'ago' : 'to go'}
        <br />
        {title}
      </span>
    </div>
  );
}

interface TasksProps {
  title: string;
  project?: string;
  status?: (typeof STATUSES)[number][];
  limit?: number;
}

function Tasks({ title, project: named, status, limit = 6 }: TasksProps) {
  const { project, names, ready, missing } = useProjectNamed(named);
  const { data } = useTasks(
    {
      project_ids: project ? [project.id] : undefined,
      status: status?.length === 1 ? status[0] : undefined,
    },
    { enabled: ready && !missing }
  );
  const wanted = STATUSES.filter(one => (status ? status.includes(one) : one !== 'done'));
  const rank = (task: TaskSummary) => wanted.indexOf(task.metadata.status as never);
  const shown = (data?.entities ?? [])
    .filter(task => rank(task) >= 0)
    .sort((a, b) => rank(a) - rank(b))
    .slice(0, limit);
  return (
    <Block title={title}>
      {missing ? (
        noProject(named)
      ) : !data ? (
        <Waiting />
      ) : shown.length === 0 ? (
        <Quiet>Nothing here right now.</Quiet>
      ) : (
        <ul className="flex flex-col gap-1 [&_.truncate]:line-clamp-2 [&_.truncate]:whitespace-normal">
          {shown.map(task => (
            <li key={task.id}>
              <TaskLine
                task={task}
                projectName={named ? undefined : names.get(String(task.metadata.project_id ?? ''))}
              />
            </li>
          ))}
        </ul>
      )}
    </Block>
  );
}

interface MemoriesProps {
  title: string;
  project?: string;
  kinds?: string[];
  about?: string;
  limit?: number;
}

function Memories({ title, project: named, kinds, about, limit = 5 }: MemoriesProps) {
  const { project, ready, missing } = useProjectNamed(named);
  const project_ids = project ? [project.id] : undefined;
  const open = ready && !missing;
  const search = useSearch(
    {
      query: about ?? '',
      types: kinds ?? KINDS,
      project_ids,
      limit,
      include_documents: false,
      include_raw_memory: false,
    },
    { enabled: open && Boolean(about) }
  );
  const newest = useEntities({
    project_ids,
    entity_type: kinds?.length === 1 ? kinds[0] : undefined,
    page_size: 100,
    sort_by: 'created_at',
    sort_order: 'desc',
  });
  const found = about
    ? search.data?.results.map(({ id, type, name }) => ({ id, type, name }))
    : newest.data?.entities
        .filter(({ entity_type }) => (kinds ?? KINDS).includes(entity_type))
        .map(({ id, entity_type, name }) => ({ id, type: entity_type as string, name }));
  return (
    <Block title={title}>
      {missing ? (
        noProject(named)
      ) : !open || !found ? (
        <Waiting />
      ) : found.length === 0 ? (
        <Quiet>Nothing saved about this yet.</Quiet>
      ) : (
        <ul className="flex flex-col gap-1">
          {found.slice(0, limit).map(({ id, type, name }) => (
            <li key={id}>
              <Link
                href={`/entities/${id}`}
                className="flex min-h-14 items-center gap-4 bg-sc-bg-elevated px-4 py-2 -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
              >
                <KindHex type={type} size="sm" />
                <span className="line-clamp-2 min-w-0 flex-1 text-lg leading-snug font-semibold break-words">
                  {name}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </Block>
  );
}

function Conversation({
  title,
  channel,
  thread,
}: {
  title: string;
  channel: string;
  thread?: string;
}) {
  const { data } = useNetFeed(channel, thread ?? null);
  return (
    <Block title={title}>
      {!data ? (
        <Waiting />
      ) : data.messages.length === 0 ? (
        <Quiet>Nobody has said anything here yet.</Quiet>
      ) : (
        <ConversationList messages={data.messages} showChannel={false} />
      )}
    </Block>
  );
}

interface PeopleProps {
  title: string;
  project?: string;
  window?: '24h' | '7d' | '30d';
}

function People({ title, project: named, window = '7d' }: PeopleProps) {
  const { project, ready, missing } = useProjectNamed(named);
  const { data } = useTeamActivity(
    { window, projectIds: project ? [project.id] : undefined },
    { enabled: ready && !missing }
  );
  return (
    <Block title={title}>
      {missing ? (
        noProject(named)
      ) : !data ? (
        <Waiting />
      ) : data.people.length === 0 ? (
        <Quiet>Nobody has been around lately.</Quiet>
      ) : (
        <ul className="flex flex-wrap gap-1">
          {data.people.map(person => (
            <li
              key={person.user_id}
              className="flex flex-[1_1_12rem] items-center gap-4 bg-sc-bg-elevated px-5 py-4"
            >
              <PersonAvatar
                name={person.name}
                seed={person.user_id}
                avatarUrl={person.avatar_url}
              />
              <span className="truncate text-lg font-bold font-wide">{person.name}</span>
            </li>
          ))}
        </ul>
      )}
    </Block>
  );
}

/** Draws one component. The props have been checked against the catalog. */
export function drawPart(component: string, props: Record<string, unknown>, children: ReactNode) {
  const checked = props as never;
  switch (component) {
    case 'Stack':
      return <div className="flex min-w-0 flex-col gap-9">{children}</div>;
    case 'Columns':
      return (
        <div className="grid items-start gap-x-10 gap-y-9 lg:auto-cols-fr lg:grid-flow-col">
          {children}
        </div>
      );
    case 'Note':
      return <p className="max-w-[38em] text-xl text-sc-fg-muted">{String(props.text)}</p>;
    case 'Countdown':
      return <Countdown {...(checked as { title: string; date: string })} />;
    case 'WorkCounts':
      return <WorkCounts {...(checked as { project?: string })} />;
    case 'Progress':
      return <Progress {...(checked as { title: string; project: string })} />;
    case 'Tasks':
      return <Tasks {...(checked as TasksProps)} />;
    case 'Memories':
      return <Memories {...(checked as MemoriesProps)} />;
    case 'Conversation':
      return <Conversation {...(checked as { title: string; channel: string; thread?: string })} />;
    case 'People':
      return <People {...(checked as PeopleProps)} />;
    default:
      return null;
  }
}
