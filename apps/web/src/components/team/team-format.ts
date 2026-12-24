import { countWord } from '@/components/home/home-format';
import { presenceFor } from '@/components/net/net-format';
import { agentName } from '@/lib/agent-name';
import type { TeamActivityCounts, TeamActivityItem, TeamActivityPerson } from '@/lib/api/activity';
import type { NetFeedResponse, NetMessage, NetPresenceResponse } from '@/lib/api/net';
import { activityDayKey, teamActivityTotal } from '@/lib/constants/activity';

// ---------------------------------------------------------------------------
// Words
// ---------------------------------------------------------------------------

const IRREGULAR: Record<string, string> = { memory: 'memories', person: 'people' };

/** "one decision", "12 how-tos", "two people". */
export function counted(count: number, noun: string): string {
  return `${countWord(count)} ${count === 1 ? noun : (IRREGULAR[noun] ?? `${noun}s`)}`;
}

/** "a", "a and b", "a, b and c". */
export function inWords(parts: string[]): string {
  if (parts.length < 2) return parts.join('');
  return `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`;
}

const NAMED = [
  ['decisions', 'decision', 'decision'],
  ['procedures', 'procedure', 'how-to'],
  ['notes', 'note', 'note'],
  ['captures', 'raw_memory', 'capture'],
] as const;

/** Kinds named before the rest become "35 more". */
const NAMED_SHOWN = 2;

export interface DidPart {
  /** The kind of memory, what happened to a task, or `other` for the rest. */
  kind: string;
  count: number;
  word: string;
}

const plural = (count: number, noun: string) => (count === 1 ? noun : `${noun}s`);

/** What a person got done, a part for each thing worth a number. Empty when there is none. */
export function didParts(counts: TeamActivityCounts): DidPart[] {
  const { tasks_completed: finished, tasks_created: opened } = counts;
  const parts: DidPart[] = [];
  if (finished > 0) {
    parts.push({ kind: 'done', count: finished, word: `${plural(finished, 'task')} done` });
  }
  if (opened > 0) {
    parts.push({ kind: 'task', count: opened, word: `${plural(opened, 'task')} opened` });
  }
  const named = NAMED.filter(([key]) => counts[key] > 0)
    .sort(([a], [b]) => counts[b] - counts[a])
    .slice(0, NAMED_SHOWN);
  for (const [key, kind, noun] of named) {
    parts.push({ kind, count: counts[key], word: plural(counts[key], noun) });
  }
  const saved = teamActivityTotal(counts) - finished - opened;
  const rest = saved - named.reduce((sum, [key]) => sum + counts[key], 0);
  if (rest > 0) {
    // New projects and epics are in here too, so it is not "35 more memories".
    parts.push({ kind: 'other', count: rest, word: named.length > 0 ? 'more' : 'saved' });
  }
  return parts;
}

// ---------------------------------------------------------------------------
// The room: people, and the agents working for them
// ---------------------------------------------------------------------------

export interface RoomAgent {
  /** The label the agent gave itself, such as "Claude Code". Untrusted text. */
  name: string;
  listening: boolean;
  lastPostAt: string | null;
}

export interface RoomPerson {
  person: TeamActivityPerson;
  /** Listening ones first, then whoever talked last. */
  agents: RoomAgent[];
  listening: boolean;
  lastPostAt: string | null;
  /** The last thing one of their agents said. */
  said: NetMessage | null;
  /** Saved, finished or talking inside the window, or listening on a page about every project. */
  around: boolean;
}

export interface Room {
  /** Listening people first, otherwise in the order they came. */
  around: RoomPerson[];
  quiet: RoomPerson[];
  /** Agents seen, or null when the feed does not reach back far enough to count them. */
  agentCount: number | null;
  listeningCount: number;
}

/**
 * Everyone on the team with the agents working for them, from what they saved,
 * what their agents said since `since`, and who is listening right now.
 *
 * With projects picked, only work and talk in them count. Presence does not say
 * which project it is about, so it still marks who is listening and no more.
 */
export function roomFor(
  people: TeamActivityPerson[],
  presence: NetPresenceResponse | null,
  feed: Pick<NetFeedResponse, 'messages' | 'more'> | undefined,
  since: string,
  projectIds: string[] = []
): Room {
  const from = Date.parse(since);
  const everyProject = projectIds.length === 0;
  const byId = new Map<string, RoomPerson>(
    people.map(person => [
      person.user_id,
      {
        person,
        agents: [],
        listening: false,
        lastPostAt: null,
        said: null,
        around: teamActivityTotal(person.counts) > 0,
      },
    ])
  );
  const agentOf = (entry: RoomPerson, label: string | null): RoomAgent | null => {
    if (!label) return null;
    const name = agentName(label);
    let agent = entry.agents.find(known => known.name === name);
    if (!agent) {
      agent = { name, listening: false, lastPostAt: null };
      entry.agents.push(agent);
    }
    return agent;
  };
  const posted = (userId: string, label: string | null, at: string) => {
    const entry = byId.get(userId);
    if (!entry || Date.parse(at) < from) return;
    entry.around = true;
    if (!entry.lastPostAt || at > entry.lastPostAt) entry.lastPostAt = at;
    const agent = agentOf(entry, label);
    if (agent && (!agent.lastPostAt || at > agent.lastPostAt)) agent.lastPostAt = at;
  };

  const { listening, recent } = presence
    ? presenceFor(presence, null)
    : { listening: [], recent: [] };
  for (const watcher of listening) {
    const entry = byId.get(watcher.user_id);
    if (!entry) continue;
    entry.listening = true;
    if (everyProject) entry.around = true;
    const agent = agentOf(entry, watcher.agent);
    if (agent) agent.listening = true;
  }
  if (everyProject) {
    for (const poster of recent) posted(poster.user_id, poster.agent, poster.last_post_at);
  }
  const messages = feed?.messages ?? [];
  for (const message of messages) {
    if (!everyProject && !(message.project_id && projectIds.includes(message.project_id))) continue;
    const { user_id: userId, agent } = message.author;
    posted(userId, agent, message.created_at);
    const entry = byId.get(userId);
    // An event is the server noting a fact, not somebody talking.
    if (entry && message.kind !== 'event' && Date.parse(message.created_at) >= from) {
      entry.said = message;
    }
  }

  const room = [...byId.values()];
  for (const entry of room) {
    entry.agents.sort(
      (a, b) =>
        Number(b.listening) - Number(a.listening) ||
        (b.lastPostAt ?? '').localeCompare(a.lastPostAt ?? '')
    );
  }
  const atWork = (agent: RoomAgent) => everyProject || agent.lastPostAt !== null;
  const reachesBack =
    feed !== undefined &&
    (!feed.more || messages.length === 0 || Date.parse(messages[0].created_at) <= from);
  return {
    around: room
      .filter(entry => entry.around)
      .sort((a, b) => Number(b.listening) - Number(a.listening)),
    quiet: room.filter(entry => !entry.around),
    agentCount: reachesBack
      ? room.reduce((sum, entry) => sum + entry.agents.filter(atWork).length, 0)
      : null,
    listeningCount: listening.filter(watcher => byId.has(watcher.user_id)).length,
  };
}

/** The one line the page says first. */
export function roomHeadline({ around, agentCount }: Room): string {
  if (around.length === 0) return 'all quiet.';
  const people = counted(around.length, 'person');
  return agentCount ? `${people}, ${counted(agentCount, 'agent')} at work.` : `${people} at work.`;
}

/** What everyone in the window added up to. */
export function teamDid(people: TeamActivityPerson[]): DidPart[] {
  const total = (key: keyof TeamActivityCounts) =>
    people.reduce((sum, person) => sum + (person.counts[key] ?? 0), 0);
  return didParts({
    captures: total('captures'),
    decisions: total('decisions'),
    notes: total('notes'),
    procedures: total('procedures'),
    other: total('other'),
    tasks_created: total('tasks_created'),
    tasks_completed: total('tasks_completed'),
  });
}

// ---------------------------------------------------------------------------
// The feed
// ---------------------------------------------------------------------------

/** Fewer than this many of one kind stay on rows of their own. */
const FOLD_AT = 3;

export interface FeedEntry {
  key: string;
  /** One item, or several of one kind by one person, newest first. */
  items: TeamActivityItem[];
}

export interface FeedDay {
  key: string;
  /** An item from the day, to name it by. */
  sample: string;
  entries: FeedEntry[];
}

function kindKey(item: TeamActivityItem): string {
  return item.kind === 'entity' ? `entity:${item.entity_type ?? ''}` : item.kind;
}

/**
 * One person's unbroken stretch of work, with three or more of a kind folded
 * together. An entry sits where its newest item was.
 */
function foldStretch(stretch: TeamActivityItem[]): FeedEntry[] {
  const kinds = new Map<string, TeamActivityItem[]>();
  for (const item of stretch) {
    const key = kindKey(item);
    const same = kinds.get(key);
    if (same) same.push(item);
    else kinds.set(key, [item]);
  }
  const entries: FeedEntry[] = [];
  for (const item of stretch) {
    const key = kindKey(item);
    const same = kinds.get(key) ?? [item];
    if (same.length < FOLD_AT) entries.push({ key: `${key}:${item.id}`, items: [item] });
    // Named after its oldest item, which stays put while newer ones join.
    else if (same[0] === item) entries.push({ key: `fold:${key}:${same.at(-1)?.id}`, items: same });
  }
  return entries;
}

/** The feed by local day, newest first, with each person's bursts folded by kind. */
export function feedDays(items: TeamActivityItem[]): FeedDay[] {
  const days: FeedDay[] = [];
  let stretch: TeamActivityItem[] = [];
  const close = () => {
    if (stretch.length > 0) days.at(-1)?.entries.push(...foldStretch(stretch));
    stretch = [];
  };
  for (const item of items) {
    const key = activityDayKey(item.at);
    if (days.at(-1)?.key !== key) {
      close();
      days.push({ key, sample: item.at, entries: [] });
    } else if (stretch.at(-1)?.actor_id !== item.actor_id) {
      close();
    }
    stretch.push(item);
  }
  close();
  return days;
}
