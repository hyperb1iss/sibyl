'use client';

import Link from 'next/link';
import { type FormEvent, type ReactNode, useMemo, useState } from 'react';
import { netHref } from '@/components/net/net-format';
import { RelativeTime, SafeText } from '@/components/net/net-primitives';
import { PersonAvatar } from '@/components/team/person-avatar';
import { Xmark } from '@/components/ui/icons';
import { KindHex } from '@/components/ui/kind-hex';
import type { HomeResponse, HomeSection } from '@/lib/api/home';
import type { NetMessage } from '@/lib/api/net';
import type { TaskStatus } from '@/lib/api/work-items';
import { isMemoryType } from '@/lib/constants/entities';
import { useEntities, useOrgMetrics, useSearch, useTasks } from '@/lib/hooks';
import { useTeamActivity } from '@/lib/hooks/activity';
import { useNetFeed, useNetPresence } from '@/lib/hooks/net';
import { useMyInbox } from '@/lib/hooks/net-identity';
import { countOf } from './home-format';
import { Conversation, Roster, teammates } from './live-team';
import { TaskLine } from './task-line';
import { WorkTiles } from './work-tiles';

type Project = { id: string; name: string };

const SHOWN = 5;
/** The order the lists below are asked for in. A section's own order is the one that shows. */
const STATUS_ORDER: TaskStatus[] = ['doing', 'review', 'blocked', 'todo', 'done'];
const WHY: Record<HomeSection['why'], string> = {
  they_asked: 'you asked for this',
  sent_to_them: 'sent to you',
  their_task: 'yours',
  they_take_part: "you're in this one",
  new_to_them: 'new to you',
  team: 'the whole team',
};

/** Letters nobody has answered: no word from the reader in that thread since. */
export function unanswered(letters: NetMessage[], feed: NetMessage[], me: string): NetMessage[] {
  return letters.filter(
    letter =>
      letter.author.user_id !== me &&
      !letter.thread?.startsWith('task:') &&
      !feed.some(
        said =>
          said.author.user_id === me &&
          said.thread === letter.thread &&
          said.created_at > letter.created_at
      )
  );
}

export function useWaiting(me: string): NetMessage[] {
  const letters = useNetFeed(useMyInbox(), null);
  const feed = useNetFeed(null, null);
  return useMemo(
    () => unanswered(letters.data?.messages ?? [], feed.data?.messages ?? [], me).reverse(),
    [letters.data, feed.data, me]
  );
}

function useMyTasks(project: string | undefined, statuses: TaskStatus[], theirs: boolean) {
  const inbox = useMyInbox();
  const ask = { project_ids: project ? [project] : undefined };
  const lists = [
    useTasks({ ...ask, status: 'doing' }, { enabled: statuses.includes('doing') }),
    useTasks({ ...ask, status: 'review' }, { enabled: statuses.includes('review') }),
    useTasks({ ...ask, status: 'blocked' }, { enabled: statuses.includes('blocked') }),
    useTasks({ ...ask, status: 'todo' }, { enabled: statuses.includes('todo') }),
    useTasks({ ...ask, status: 'done' }, { enabled: statuses.includes('done') }),
  ];
  const shown = statuses
    .flatMap(status => lists[STATUS_ORDER.indexOf(status)]?.data?.entities ?? [])
    .filter(task => !theirs || (inbox && task.metadata.assignees?.includes(inbox)));
  return {
    shown,
    ready: lists.every((list, at) => !statuses.includes(STATUS_ORDER[at]) || list.data),
  };
}

const Quiet = ({ children }: { children: ReactNode }) => (
  <p className="bg-sc-bg-elevated px-5 py-5 text-lg text-sc-fg-muted">{children}</p>
);
const Waiting = () => <div className="h-14 animate-pulse bg-sc-bg-elevated" aria-busy="true" />;

function Inbox({ waiting }: { waiting: NetMessage[] }) {
  if (waiting.length === 0) return <Quiet>You've answered everyone.</Quiet>;
  return (
    <ul className="flex flex-col gap-1">
      {waiting.slice(0, SHOWN).map(letter => (
        <li key={letter.id}>
          <Link
            href={netHref(letter.channel, letter.thread)}
            className="flex gap-5 bg-sc-bg-elevated px-5 py-5 -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
          >
            <PersonAvatar name={letter.author.name ?? '?'} seed={letter.author.user_id} size="md" />
            <span className="min-w-0 flex-1">
              <span className="block text-sc-fg-muted">
                <span className="font-semibold text-sc-fg-primary">
                  <SafeText text={letter.author.name ?? 'someone'} />
                </span>
                , <RelativeTime iso={letter.created_at} />
              </span>
              <span className="mt-1 line-clamp-6 text-xl leading-snug font-medium break-words">
                <SafeText text={letter.body} />
              </span>
            </span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function Tasks({
  section,
  project,
}: {
  section: HomeSection & { part: 'tasks' };
  project?: Project;
}) {
  const { shown, ready } = useMyTasks(project?.id, section.status, section.whose === 'theirs');
  if (!ready) return <Waiting />;
  if (shown.length === 0) return <Quiet>Nothing here right now.</Quiet>;
  return (
    <ul className="flex flex-col gap-1">
      {shown.slice(0, SHOWN).map(task => (
        <li key={task.id} className="[&_.flex-1]:line-clamp-2">
          <TaskLine task={task} projectName={undefined} />
        </li>
      ))}
    </ul>
  );
}

function Thread({ channel, thread }: { channel: string; thread: string }) {
  const { data } = useNetFeed(channel, thread);
  if (!data) return <Waiting />;
  if (data.messages.length === 0) return <Quiet>Nobody has said anything here lately.</Quiet>;
  return <Conversation messages={data.messages.slice(-4)} />;
}

function Memories({
  section,
  project,
}: {
  section: HomeSection & { part: 'memories' };
  project?: Project;
}) {
  const { about, kinds } = section;
  const project_ids = project ? [project.id] : undefined;
  const wanted = (type: string) => (kinds.length > 0 ? kinds.includes(type) : isMemoryType(type));
  const closest = useSearch(
    {
      query: about ?? '',
      types: kinds.length > 0 ? kinds : undefined,
      project_ids,
      limit: SHOWN,
      include_documents: false,
      include_raw_memory: false,
    },
    { enabled: Boolean(about) }
  );
  const newest = useEntities({
    project_ids,
    page_size: 100,
    sort_by: 'created_at',
    sort_order: 'desc',
  });
  const found = about
    ? closest.data?.results
    : newest.data?.entities.map(({ id, entity_type, name }) => ({
        id,
        name,
        type: String(entity_type),
      }));
  if (!found) return <Waiting />;
  const shown = found.filter(({ type }) => wanted(type)).slice(0, SHOWN);
  if (shown.length === 0) return <Quiet>Nothing saved about this yet.</Quiet>;
  return (
    <ul className="flex flex-col gap-1">
      {shown.map(({ id, type, name }) => (
        <li key={id}>
          <Link
            href={`/entities/${id}`}
            className="flex min-h-14 items-center gap-4 bg-sc-bg-elevated px-4 py-2 -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
          >
            <KindHex type={type} size="sm" labelled={false} />
            <span className="line-clamp-2 min-w-0 flex-1 text-lg leading-snug font-semibold break-words">
              {name}
            </span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function Work({ project }: { project?: Project }) {
  const { data } = useOrgMetrics();
  if (!data) return <Waiting />;
  const work = project
    ? data.projects_summary.find(({ id }) => id === project.id)
    : data.status_distribution;
  return work ? (
    <div className="[&_ul]:mt-0">
      <WorkTiles work={work} />
    </div>
  ) : null;
}

function Team() {
  const { data } = useTeamActivity({ window: '24h' });
  const presence = useNetPresence();
  const mates = useMemo(() => teammates(data?.people ?? [], presence), [data, presence]);
  return mates.length > 0 ? <Roster mates={mates} /> : <Quiet>Nobody has been around today.</Quiet>;
}

function Body({
  section,
  waiting,
  project,
}: {
  section: HomeSection;
  waiting: NetMessage[];
  project?: Project;
}) {
  switch (section.part) {
    case 'inbox':
      return <Inbox waiting={waiting} />;
    case 'tasks':
      return <Tasks section={section} project={project} />;
    case 'conversation':
      return <Thread channel={section.channel} thread={section.thread} />;
    case 'memories':
      return <Memories section={section} project={project} />;
    case 'work':
      return <Work project={project} />;
    case 'team':
      return <Team />;
  }
}

/** Two halves in a row share it. A half with nothing beside it takes the row. */
export function rows(sections: HomeSection[]): HomeSection[][] {
  const out: HomeSection[][] = [];
  for (const section of sections) {
    const last = out.at(-1);
    if (section.width === 'half' && last?.length === 1 && last[0].width === 'half')
      last.push(section);
    else out.push([section]);
  }
  return out;
}

/** What the page says first, from what is true right now. */
export function leadLine(waiting: NetMessage[], mine: number): string | null {
  const people = new Set(waiting.map(letter => letter.author.user_id));
  if (people.size === 1) return `${waiting[0].author.name ?? 'someone'} is waiting for you.`;
  if (people.size > 1)
    return `${countOf(people.size, 'person').replace('persons', 'people')} are waiting for you.`;
  return mine > 0 ? `${countOf(mine, 'thing')} on your plate.` : null;
}

function Wishes({
  wishes,
  busy,
  failed,
  onWish,
  onForget,
}: {
  wishes: string[];
  busy: boolean;
  failed: boolean;
  onWish: (wish: string) => void;
  onForget: (wish: string) => void;
}) {
  const [text, setText] = useState('');
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (text.trim().length < 2) return;
    onWish(text.trim());
    setText('');
  };
  return (
    <section aria-labelledby="wishes-heading" className="mt-16">
      <h2 id="wishes-heading" className="text-title">
        what do you want here?
      </h2>
      <p className="mt-2 max-w-[38em] text-lg text-sc-fg-muted">
        Sibyl lays this page out for you, from what's going on around you. Say what you'd rather see
        and it remembers.
      </p>
      <form onSubmit={submit} className="mt-5 flex gap-1">
        <input
          value={text}
          onChange={event => setText(event.target.value)}
          disabled={busy}
          maxLength={200}
          aria-label="What you want on this page"
          placeholder={busy ? 'laying it out again…' : 'i mostly do reviews, lead with those'}
          className="min-h-13 min-w-0 flex-1 bg-sc-bg-elevated px-5 text-lg placeholder:text-sc-fg-muted"
        />
        <button
          type="submit"
          disabled={busy || text.trim().length < 2}
          className="min-h-13 bg-fill-magenta px-6 text-lg font-bold text-fill-ink disabled:bg-sc-bg-surface disabled:text-sc-fg-muted"
        >
          tell Sibyl
        </button>
      </form>
      {failed && <p className="mt-3 text-lg text-sc-red">That didn't go through. Try it again.</p>}
      {wishes.length > 0 && (
        <ul className="mt-4 flex flex-wrap gap-1">
          {wishes.map(wish => (
            <li key={wish} className="flex min-h-11 items-center bg-sc-bg-elevated pl-4">
              <span className="break-words">{wish}</span>
              <button
                type="button"
                onClick={() => onForget(wish)}
                disabled={busy}
                aria-label={`Forget "${wish}"`}
                className="flex size-11 items-center justify-center text-sc-fg-muted hover:text-sc-fg-primary"
              >
                <Xmark width={18} height={18} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** The home Sibyl laid out for one person. */
export function ShapedHome({
  home,
  me,
  projects,
  fallbackLine,
  aside,
  change,
}: {
  home: HomeResponse & { layout: NonNullable<HomeResponse['layout']> };
  me: string;
  projects: Project[];
  /** What the page says when nothing is waiting for them. */
  fallbackLine: string;
  aside: ReactNode;
  change: {
    isPending: boolean;
    isError: boolean;
    mutate: (c: { wish?: string; forget?: string }) => void;
  };
}) {
  const waiting = useWaiting(me);
  const { shown: mine } = useMyTasks(undefined, ['doing', 'review', 'blocked'], true);
  const [lead, ...rest] = home.layout.sections;
  const draw = (section: HomeSection) => (
    <section key={JSON.stringify(section)} className="min-w-0">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-6">
        <h2 className="text-xl font-bold font-wide">{section.title}</h2>
        <p className="shrink-0 text-sc-fg-muted">
          {section.why === 'their_task' && section.part !== 'tasks'
            ? 'for your work'
            : WHY[section.why]}
        </p>
      </div>
      <Body
        section={section}
        waiting={waiting}
        project={projects.find(({ name }) => 'project' in section && name === section.project)}
      />
    </section>
  );
  return (
    <>
      <div
        className={`grid items-start gap-x-12 gap-y-10 ${aside ? 'xl:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]' : ''}`}
      >
        <div className="flex min-w-0 flex-col gap-9">
          <h1 className="text-display text-balance">
            {leadLine(waiting, mine.length) ?? fallbackLine}
          </h1>
          {draw(lead)}
        </div>
        {aside}
      </div>
      <div className="mt-12 flex flex-col gap-11">
        {rows(rest).map(row => (
          <div
            key={row.map(section => section.title).join()}
            className={`grid items-start gap-x-10 gap-y-11 ${row.length > 1 ? 'lg:grid-cols-2' : ''}`}
          >
            {row.map(draw)}
          </div>
        ))}
      </div>
      <Wishes
        wishes={home.wishes}
        busy={change.isPending}
        failed={change.isError}
        onWish={wish => change.mutate({ wish })}
        onForget={forget => change.mutate({ forget })}
      />
    </>
  );
}
