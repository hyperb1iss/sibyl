import { authorName, decisionMemoryHref } from '@/components/net/net-format';
import { statusLook } from '@/components/tasks/task-state';
import { type IconComponent, Plus, STATUS_ICONS } from '@/components/ui/icons';
import { agentName } from '@/lib/agent-name';
import type { TeamActivityItem, TeamActivityProjectTotal } from '@/lib/api/activity';
import type { NetMessage } from '@/lib/api/net';
import { activityLook } from '@/lib/constants/activity';
import { isMemoryType } from '@/lib/constants/entities';
import type { TaskStatusType } from '@/lib/constants/tasks';

export interface Doer {
  id: string;
  name: string;
  avatarUrl: string | null;
  agent: string | null;
}

/** One thing somebody did: saved, moved or finished something, or said something. */
export interface Happening {
  id: string;
  at: number;
  doer: Doer;
  /** What they did, read after their name: "saved a decision". */
  verb: string;
  words: string;
  /** The hexagon it gets. Something said shows who said it instead. */
  look: { icon: IconComponent; fill: string } | null;
  /** What there is to open and put right. A note is what was said, word for word. */
  opens: { kind: 'task' | 'memory' | 'note'; id: string; href: string } | null;
  /** The page of something that is looked after there: a project, a plan. */
  page: string | null;
}

/** A line of work: one subject people talk about, or what lands in one project. */
export interface Stream {
  key: string;
  name: string;
  /** What the name leaves out: where a conversation is about. */
  about: string | null;
  /** Oldest first. */
  happenings: Happening[];
  /** How many more came before the ones listed. */
  earlier: number;
  /** Everyone in it, whoever did something last first. */
  doers: Doer[];
  /** Where to say something about it, when it has a conversation. */
  talk: { channel: string; thread: string } | null;
}

export const MINUTE = 60_000;
export const HOUR = 60 * MINUTE;
export const DAY = 24 * HOUR;

const TASK_THREAD = 'task:';

const REFERENCE = /^gh:[^/]+\/([^#]+)#(\d+)$/;

/** Whether a thread is named by what it is about elsewhere, and not in words. */
export const isReference = (thread: string) => REFERENCE.test(thread);

/** `gh:acme/shop#58` reads as "shop #58"; a thread named in words keeps them. */
export function subjectName(thread: string): string {
  const reference = REFERENCE.exec(thread);
  return reference ? `${reference[1]} #${reference[2]}` : thread;
}

/** How a conversation opened, cut to its first sentence. */
export function openingWords(body: string): string {
  const line = body.trim().split('\n')[0];
  const sentence = /^.{12,}?[.!?](?=\s|$)/.exec(line)?.[0].replace(/\.$/, '') ?? line;
  return sentence.length > 72 ? `${sentence.slice(0, 70).replace(/\s+\S*$/, '')}…` : sentence;
}

function kindOf({ kind, entity_type }: TeamActivityItem) {
  if (kind === 'task_created' || kind === 'task_completed') return 'task';
  if (kind === 'capture') return 'note';
  // Deleting a project takes its work with it, so it never opens as a memory.
  return isMemoryType(entity_type ?? kind) ? 'memory' : null;
}

function fromItem(item: TeamActivityItem): Happening {
  const { verb, noun, icon, fill } = activityLook(item);
  const kind = kindOf(item);
  return {
    id: `${item.kind}:${item.id}`,
    at: Date.parse(item.at),
    verb: `${verb} ${/^[aeiou]/.test(noun) ? 'an' : 'a'} ${noun}`,
    // A task's own icon has a check in it, which reads as done.
    look: { icon: item.kind === 'task_created' ? Plus : icon, fill },
    opens: kind && { kind, id: item.id, href: item.href },
    page: kind ? null : item.href,
    words: item.title,
    doer: {
      id: item.actor_id,
      name: item.actor_name ?? 'someone',
      avatarUrl: item.actor_avatar_url ?? null,
      agent: null,
    },
  };
}

/** The first line the server writes on a task's thread, by what happened to the task. */
const TASK_STEPS: Record<string, { verb: string; status: TaskStatusType }> = {
  Assigned: { verb: 'handed over', status: 'todo' },
  Unassigned: { verb: 'took back', status: 'todo' },
  Started: { verb: 'started', status: 'doing' },
  Blocked: { verb: 'got stuck on', status: 'blocked' },
  Unblocked: { verb: 'got moving again on', status: 'doing' },
  'In review': { verb: 'sent for review', status: 'review' },
  Completed: { verb: 'finished', status: 'done' },
  Archived: { verb: 'archived', status: 'backlog' },
};

const isFinish = ({ thread, body }: NetMessage) =>
  !!thread?.startsWith(TASK_THREAD) && body.startsWith('Completed: ');

function fromMessage(message: NetMessage): Happening {
  const { author, body, thread } = message;
  const happening: Happening = {
    id: message.id,
    at: Date.parse(message.created_at),
    verb: 'said',
    look: null,
    opens: null,
    page: null,
    words: body,
    doer: {
      id: author.user_id,
      name: authorName(author),
      avatarUrl: null,
      agent: author.agent ? agentName(author.agent) : null,
    },
  };
  if (message.kind === 'decision') {
    const { icon, fill } = activityLook({ kind: 'decision', entity_type: 'decision' });
    const id = message.decision_memory_id;
    return {
      ...happening,
      verb: 'decided',
      look: { icon, fill },
      opens: id ? { kind: 'note', id, href: decisionMemoryHref(id) } : null,
    };
  }
  if (!thread?.startsWith(TASK_THREAD)) return happening;
  const id = thread.slice(TASK_THREAD.length);
  const [, label, title] =
    /^([A-Z][a-z ]+): (.+?)(?: \(task [^)]+\))?$/.exec(body.split('\n')[0]) ?? [];
  const step = TASK_STEPS[label];
  const opens = { kind: 'task' as const, id, href: `/tasks/${id}` };
  if (!step) return { ...happening, opens };
  const { fill } = statusLook(step.status);
  return {
    ...happening,
    verb: step.verb,
    words: title,
    look: { icon: STATUS_ICONS[step.status], fill },
    opens,
  };
}

const ELSEWHERE = { key: 'elsewhere', name: 'everything else', about: null };

type Home = Pick<Stream, 'key' | 'name' | 'about'>;

function projectHome(id: string | null | undefined, names: ReadonlyMap<string, string>): Home {
  const name = id ? names.get(id) : undefined;
  return name ? { key: `project:${id}`, name, about: null } : ELSEWHERE;
}

export const threadKey = (channel: string, thread: string) => JSON.stringify([channel, thread]);

/** Which stream a message belongs to, or null when it is a word in somebody's ear. */
function messageHome(
  message: NetMessage,
  names: ReadonlyMap<string, string>,
  openings: ReadonlyMap<string, string | null>
): Home | null {
  const { thread, channel } = message;
  if (thread?.startsWith(TASK_THREAD)) return projectHome(message.project_id, names);
  if (thread) {
    const subject = subjectName(thread);
    const opening = subject === thread ? null : openings.get(thread);
    return {
      key: `thread:${thread}`,
      name: opening ? openingWords(opening) : subject,
      about: opening ? subject : null,
    };
  }
  return channel.startsWith('#')
    ? { key: `channel:${channel}`, name: channel.slice(1), about: null }
    : null;
}

/**
 * What was said about the projects in view. Most messages name no project, so one
 * goes by the rest of its conversation, and a conversation that names none is
 * everybody's.
 */
export function messagesInView(
  messages: NetMessage[],
  projectIds: readonly string[] | undefined
): NetMessage[] {
  if (!projectIds?.length) return messages;
  const named = new Map<string, boolean>();
  for (const { thread, project_id, project_closed } of messages)
    if (thread && (project_id || project_closed))
      named.set(thread, named.get(thread) || projectIds.includes(project_id ?? ''));
  return messages.filter(({ thread, project_id, project_closed }) => {
    if (project_closed) return false;
    if (project_id) return projectIds.includes(project_id);
    if (!thread) return true;
    return named.get(thread) ?? !thread.startsWith(TASK_THREAD);
  });
}

/** The server tells everyone a step concerns, so the same one can be there several times. */
function withoutRepeats(messages: NetMessage[]): NetMessage[] {
  const told = new Map<string, number>();
  return messages.filter(({ thread, author, body, created_at }) => {
    if (!thread?.startsWith(TASK_THREAD)) return true;
    const step = JSON.stringify([thread, author.user_id, body]);
    const at = Date.parse(created_at);
    const before = told.get(step);
    told.set(step, at);
    return before === undefined || at - before > MINUTE;
  });
}

/** Sorts everything that happened since then into streams, the one that moved last first. */
export function streamsFrom(
  items: TeamActivityItem[],
  messages: NetMessage[],
  projectNames: ReadonlyMap<string, string>,
  {
    totals = [],
    since = 0,
    begun,
  }: {
    totals?: TeamActivityProjectTotal[];
    since?: number;
    /** When each thread began, by `threadKey`. */
    begun?: ReadonlyMap<string, number>;
  } = {}
): Stream[] {
  // Work names its own project, even one that is no longer in the list.
  const names = new Map(projectNames);
  for (const { project_id, project_name } of items)
    if (project_id && project_name) names.set(project_id, project_name);
  // What the server also wrote on a thread, a decision or a finished task, happened once.
  const decided = new Set(messages.map(message => message.decision_memory_id));
  const finished = new Set(
    items.filter(({ kind }) => kind === 'task_completed').map(({ id }) => `${TASK_THREAD}${id}`)
  );
  // The first message names a conversation, even after it slides out of the day. Once
  // it is not among the messages at all, the oldest one there is only a reply.
  const said = [...messages].sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at));
  const openings = new Map<string, string | null>();
  for (const { channel, thread, body, created_at } of said) {
    if (!thread || openings.has(thread)) continue;
    const start = begun?.get(threadKey(channel, thread)) ?? Number.POSITIVE_INFINITY;
    openings.set(thread, Date.parse(created_at) <= start ? body : null);
  }
  const told = withoutRepeats(said);
  const all: { happening: Happening; home: Home | null; talk: Stream['talk'] }[] = [
    ...items
      .filter(item => !decided.has(item.id))
      .map(item => ({
        happening: fromItem(item),
        home: projectHome(item.project_id, names),
        talk: null,
      })),
    ...told
      .filter(message => !(isFinish(message) && finished.has(message.thread ?? '')))
      .map(message => ({
        happening: fromMessage(message),
        home: messageHome(message, names, openings),
        talk:
          message.channel.startsWith('#') && !message.thread?.startsWith(TASK_THREAD)
            ? { channel: message.channel, thread: message.thread ?? '' }
            : null,
      })),
  ]
    .filter(({ happening }) => happening.at >= since)
    .sort((a, b) => a.happening.at - b.happening.at);

  const streams = new Map<string, Stream>();
  for (const { happening, home, talk } of all) {
    if (!home) continue;
    const stream = streams.get(home.key) ?? {
      ...home,
      happenings: [],
      earlier: 0,
      doers: [],
      talk: null,
    };
    streams.set(home.key, stream);
    stream.happenings.push(happening);
    stream.talk = talk ?? stream.talk;
    const known = stream.doers.find(({ id }) => id === happening.doer.id);
    stream.doers = [
      {
        ...happening.doer,
        agent: happening.doer.agent ?? known?.agent ?? null,
        avatarUrl: happening.doer.avatarUrl ?? known?.avatarUrl ?? null,
      },
      ...stream.doers.filter(({ id }) => id !== happening.doer.id),
    ];
  }
  for (const { project_id, events } of totals) {
    const stream = streams.get(projectHome(project_id, names).key);
    if (!stream) continue;
    // A task that finished before the listed ones is counted, and its thread may show it.
    const shown = told.filter(
      message =>
        isFinish(message) &&
        message.project_id === project_id &&
        !finished.has(message.thread ?? '') &&
        Date.parse(message.created_at) >= since
    ).length;
    const listed = items.filter(item => item.project_id === project_id).length;
    stream.earlier += Math.max(0, events - listed - shown);
  }
  return [...streams.values()].sort((a, b) => lastAt(b) - lastAt(a));
}

export const lastAt = (stream: Stream) => stream.happenings.at(-1)?.at ?? 0;

/** How time runs along a track. */
export interface Scale {
  span: number;
  /** The newest stretch this long runs evenly. What is older gets closer and closer together. */
  fine: number;
  /** `minor` ones are left out where there is little room. The last one ends the track. */
  marks: { label: string; age: number; minor?: boolean }[];
}

/** While things move, the last few minutes get the room. */
export const LIVE: Scale = {
  span: DAY,
  fine: 3 * MINUTE,
  marks: [
    { label: 'now', age: 0 },
    { label: '10 minutes', age: 10 * MINUTE, minor: true },
    { label: 'an hour', age: HOUR },
    { label: '6 hours', age: 6 * HOUR, minor: true },
    { label: 'a day', age: DAY },
  ],
};

/** In the morning everything is hours old, so the hours get it. */
export const RESTING: Scale = {
  span: DAY,
  fine: 3 * HOUR,
  marks: [
    { label: 'now', age: 0 },
    { label: '3 hours', age: 3 * HOUR, minor: true },
    { label: '6 hours', age: 6 * HOUR },
    { label: '12 hours', age: 12 * HOUR, minor: true },
    { label: 'a day', age: DAY },
  ],
};

/** After a weekend, the days do. */
export const WEEK: Scale = {
  span: 7 * DAY,
  fine: DAY,
  marks: [
    { label: 'now', age: 0 },
    { label: 'a day', age: DAY, minor: true },
    { label: '3 days', age: 3 * DAY },
    { label: 'a week', age: 7 * DAY },
  ],
};

/** How far back something is along a track: 0 is now, 1 is the end of its span. */
export function ago(at: number, now: number, { span, fine }: Scale): number {
  const age = Math.min(span, Math.max(0, now - at));
  return Math.log(1 + age / fine) / Math.log(1 + span / fine);
}

/** A hexagon and the gap beside it. */
const STEP = 44;
/** What a count needs at the left end. */
const COUNT_ROOM = 60;

export interface Placed {
  happening: Happening;
  /** Pixels from the left end of the track. */
  x: number;
}

/**
 * Puts what happened on a track `width` wide, newest at the right end. Things
 * that would overlap queue up to the left, and what no longer fits is counted.
 */
export function placeOnTrack(
  { happenings, earlier }: Pick<Stream, 'happenings' | 'earlier'>,
  now: number,
  scale: Scale,
  width: number
): { placed: Placed[]; more: number } {
  const room = width - STEP;
  const placed: Placed[] = [];
  let edge = Number.POSITIVE_INFINITY;
  for (let index = happenings.length - 1; index >= 0; index--) {
    // Whole pixels, so what is hours old holds still between ticks.
    const x = Math.min(Math.round((1 - ago(happenings[index].at, now, scale)) * room), edge - STEP);
    if (x < (index + earlier > 0 ? COUNT_ROOM : 0)) return { placed, more: index + 1 + earlier };
    placed.push({ happening: happenings[index], x });
    edge = x;
  }
  return { placed, more: earlier };
}
