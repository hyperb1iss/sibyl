import { authorName } from '@/components/net/net-format';
import { statusLook } from '@/components/tasks/task-state';
import { type IconComponent, Plus, STATUS_ICONS } from '@/components/ui/icons';
import { agentName } from '@/lib/agent-name';
import type { TeamActivityItem, TeamActivityProjectTotal } from '@/lib/api/activity';
import type { NetMessage } from '@/lib/api/net';
import { activityLook } from '@/lib/constants/activity';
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
  /** What there is to open and put right. */
  opens: { kind: 'task' | 'memory'; id: string; href: string } | null;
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

const TASK_THREAD = 'task:';

/** `gh:acme/shop#58` reads as "shop #58"; a thread named in words keeps them. */
export function subjectName(thread: string): string {
  const reference = /^gh:[^/]+\/([^#]+)#(\d+)$/.exec(thread);
  return reference ? `${reference[1]} #${reference[2]}` : thread;
}

/** How a conversation opened, cut to its first sentence. */
export function openingWords(body: string): string {
  const line = body.trim().split('\n')[0];
  const sentence = /^.{12,}?[.!?](?=\s|$)/.exec(line)?.[0].replace(/\.$/, '') ?? line;
  return sentence.length > 72 ? `${sentence.slice(0, 70).replace(/\s+\S*$/, '')}…` : sentence;
}

function fromItem(item: TeamActivityItem): Happening {
  const { verb, noun, icon, fill } = activityLook(item);
  const isTask = item.kind === 'task_created' || item.kind === 'task_completed';
  return {
    id: `${item.kind}:${item.id}`,
    at: Date.parse(item.at),
    verb: `${verb} ${/^[aeiou]/.test(noun) ? 'an' : 'a'} ${noun}`,
    // A task's own icon has a check in it, which reads as done.
    look: { icon: item.kind === 'task_created' ? Plus : icon, fill },
    opens: { kind: isTask ? 'task' : 'memory', id: item.id, href: item.href },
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

function fromMessage(message: NetMessage): Happening {
  const { author, body, thread } = message;
  const happening: Happening = {
    id: message.id,
    at: Date.parse(message.created_at),
    verb: 'said',
    look: null,
    opens: null,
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
      opens: id ? { kind: 'memory', id, href: `/entities/${id}` } : null,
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

/** Which stream a message belongs to, or null when it is a word in somebody's ear. */
function messageHome(message: NetMessage, names: ReadonlyMap<string, string>): Home | null {
  const { thread, channel } = message;
  if (thread?.startsWith(TASK_THREAD)) return projectHome(message.project_id, names);
  if (thread) {
    const subject = subjectName(thread);
    return subject === thread
      ? { key: `thread:${thread}`, name: thread, about: null }
      : { key: `thread:${thread}`, name: openingWords(message.body), about: subject };
  }
  return channel.startsWith('#')
    ? { key: `channel:${channel}`, name: channel.slice(1), about: null }
    : null;
}

/** Sorts everything that happened into streams, the one that moved last first. */
export function streamsFrom(
  items: TeamActivityItem[],
  messages: NetMessage[],
  projectNames: ReadonlyMap<string, string>,
  totals: TeamActivityProjectTotal[] = []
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
  const all: { happening: Happening; home: Home | null; talk: Stream['talk'] }[] = [
    ...items
      .filter(item => !decided.has(item.id))
      .map(item => ({
        happening: fromItem(item),
        home: projectHome(item.project_id, names),
        talk: null,
      })),
    ...messages
      .filter(({ thread, body }) => !(finished.has(thread ?? '') && body.startsWith('Completed: ')))
      .map(message => ({
        happening: fromMessage(message),
        home: messageHome(message, names),
        talk:
          message.channel.startsWith('#') && !message.thread?.startsWith(TASK_THREAD)
            ? { channel: message.channel, thread: message.thread ?? '' }
            : null,
      })),
  ].sort((a, b) => a.happening.at - b.happening.at);

  const streams = new Map<string, Stream>();
  for (const { happening, home, talk } of all) {
    if (!home) continue;
    // The first message names a conversation.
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
    if (stream) stream.earlier += events - items.filter(i => i.project_id === project_id).length;
  }
  return [...streams.values()].sort((a, b) => lastAt(b) - lastAt(a));
}

export const lastAt = (stream: Stream) => stream.happenings.at(-1)?.at ?? 0;

const MINUTE = 60_000;
export const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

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
