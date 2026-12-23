import { countOf, countWord } from '@/components/home/home-format';
import type {
  MemoryAuditEvent,
  MemoryScope,
  MemorySourceInspectResponse,
  RawCaptureSummary,
} from '@/lib/api/memory';
import { activityDayKey } from '@/lib/constants/activity';
import { captureKind, recordHref, utcTime } from './memory-words';

/** What sort of thing happened, which is also how a row is colored. */
export type TimelineTone = 'saved' | 'read' | 'changed' | 'refused';

/** One thing that happened to memory, said the way a person would say it. */
export interface TimelineEntry {
  id: string;
  at: string | null;
  tone: TimelineTone;
  /** Sibyl did it by itself, with nobody asking. */
  automatic: boolean;
  userId: string | null;
  agent: string | null;
  scope: MemoryScope | null;
  before: string;
  subject: { words: string; href: string | null; named: boolean } | null;
  after: string;
  /** The kind of memory it is about, when known. */
  kind: string | null;
  /** How many times in a row the same thing happened. */
  times: number;
  /** What it was done with, and what came out of it, for the details. */
  from: TimelineLink[];
  made: TimelineLink[];
  event: MemoryAuditEvent | null;
}

export interface TimelineLink {
  id: string;
  href: string;
}

interface Phrase {
  tone: TimelineTone;
  before: string;
  /** What to call the thing when its title is not known. No thing, no name. */
  thing?: string;
  after?: string;
  automatic?: boolean;
}

const PHRASES: Record<string, Phrase> = {
  remember: { tone: 'saved', before: 'saved', thing: 'a note' },
  recall: { tone: 'read', before: 'looked something up' },
  context_pack: { tone: 'read', before: 'read up on the work' },
  'context_pack.deny': { tone: 'refused', before: 'asked for context and was refused' },
  reflect: { tone: 'saved', before: 'went over a session' },
  'reflect.deny': { tone: 'refused', before: 'tried to save a session and was refused' },
  'reflect.promote': {
    tone: 'saved',
    before: 'turned',
    thing: 'a note',
    after: 'into a memory',
  },
  'reflect.promote.preview': {
    tone: 'read',
    before: 'checked what',
    thing: 'a note',
    after: 'would become',
  },
  'reflect.dream_promote': {
    tone: 'saved',
    before: 'turned',
    thing: 'a note',
    after: 'into a memory',
    automatic: true,
  },
  'reflect.auto_promote': {
    tone: 'saved',
    before: 'turned',
    thing: 'a note',
    after: 'into a memory',
    automatic: true,
  },
  'reflect.dream_review': {
    tone: 'changed',
    before: 'held back',
    thing: 'a note',
    automatic: true,
  },
  'reflect.auto_review': {
    tone: 'changed',
    before: 'held back',
    thing: 'a note',
    automatic: true,
  },
  'reflect.auto_archive': {
    tone: 'changed',
    before: 'set aside',
    thing: 'a note',
    automatic: true,
  },
  inspect: { tone: 'read', before: 'opened', thing: 'a note' },
  blame: { tone: 'read', before: 'traced where', thing: 'a note', after: 'came from' },
  agent_memories: { tone: 'read', before: 'listed the memory files they imported' },
  cite: { tone: 'read', before: 'was helped by', thing: 'a memory' },
  misled: { tone: 'changed', before: 'was led wrong by', thing: 'a memory' },
  'access.preview': { tone: 'read', before: 'checked who can read', thing: 'a note' },
  'share.preview': {
    tone: 'read',
    before: 'checked what sharing',
    thing: 'a note',
    after: 'would change',
  },
  'share.apply': { tone: 'changed', before: 'shared', thing: 'a note' },
  promote: { tone: 'saved', before: 'turned', thing: 'a note', after: 'into a memory' },
  'promote.preview': {
    tone: 'read',
    before: 'checked what',
    thing: 'a note',
    after: 'would become',
  },
  correction: { tone: 'changed', before: 'corrected', thing: 'a note' },
  hide: { tone: 'changed', before: 'hid', thing: 'a note' },
  redact: { tone: 'changed', before: 'blacked out', thing: 'a note' },
  restore: { tone: 'changed', before: 'brought back', thing: 'a note' },
  delete: { tone: 'changed', before: 'deleted', thing: 'a note' },
  'delete.personal_scheduled': {
    tone: 'changed',
    before: 'asked for their private notes to be deleted',
  },
  'delete.personal_purged': {
    tone: 'changed',
    before: "deleted someone's private notes, as they asked",
    automatic: true,
  },
  mark_stale: { tone: 'changed', before: 'marked', thing: 'a note', after: 'out of date' },
  mark_wrong: { tone: 'changed', before: 'marked', thing: 'a note', after: 'wrong' },
  mark_duplicate: { tone: 'changed', before: 'marked', thing: 'a note', after: 'a repeat' },
  mark_sensitive: { tone: 'changed', before: 'marked', thing: 'a note', after: 'sensitive' },
  supersede: { tone: 'changed', before: 'replaced', thing: 'a note' },
  revise: { tone: 'changed', before: 'reworded', thing: 'a note' },
  policy_deny: { tone: 'refused', before: 'asked for something and was refused' },
  'task_learning.episode': { tone: 'saved', before: 'saved what a finished task taught' },
  'task_learning.procedure': { tone: 'saved', before: 'wrote a how-to from a finished task' },
  'task_learning.manage_denied': {
    tone: 'refused',
    before: 'tried to finish a task and was refused',
  },
};

const HELD_BACK: Record<string, string> = {
  contradiction_candidate: 'because it disagrees with another one',
  duplicate_candidate: 'because it repeats another one',
  sensitive_candidate: 'because it looks sensitive',
  stale_candidate: 'because it is out of date',
};

const SCOPES = new Set<string>([
  'private',
  'delegated',
  'project',
  'team',
  'organization',
  'shared',
  'public',
] satisfies MemoryScope[]);

function scopeFrom(value: unknown): MemoryScope | null {
  return typeof value === 'string' && SCOPES.has(value) ? (value as MemoryScope) : null;
}

/** The scope the API reports for a note, or what its author asked for. */
export function captureScope(capture: RawCaptureSummary): MemoryScope | null {
  return scopeFrom(
    capture.memory_scope ??
      capture.metadata.memory_scope ??
      capture.metadata.target_memory_scope ??
      capture.metadata.scope
  );
}

function detailCount(event: MemoryAuditEvent, key: string): number | null {
  const value = event.details[key];
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function baseAction(action: string): string {
  return action.replace(/^memory\./, '');
}

function phraseFor(event: MemoryAuditEvent): Phrase {
  const action = baseAction(event.action);
  const corrected = action.replace(/^correction\./, '');
  if (corrected !== action && corrected.endsWith('.preview')) {
    return {
      tone: 'read',
      before: 'checked what correcting',
      thing: 'a note',
      after: 'would change',
    };
  }
  const known = PHRASES[action] ?? PHRASES[corrected];
  if (event.policy_allowed === false && !(known?.automatic || known?.tone === 'refused')) {
    return known?.thing
      ? { tone: 'refused', before: 'asked for', thing: known.thing, after: 'and was refused' }
      : { tone: 'refused', before: 'asked for something and was refused' };
  }
  return known ?? { tone: 'read', before: action.replace(/[._-]+/g, ' ') };
}

/** Whether a reason was typed by someone, not filled in with a policy code. */
function isSaidReason(reason: string): boolean {
  return reason.trim() !== '' && !/^[a-z]+(_[a-z]+)+$/.test(reason.trim());
}

/** What came of it, where the record says: "and got three back". */
function outcomeOf(event: MemoryAuditEvent): string {
  const action = baseAction(event.action);
  const reason = event.details.reason;
  if (typeof reason === 'string' && isSaidReason(reason)) return `because: ${reason}`;
  if (action === 'recall') {
    const found = detailCount(event, 'result_count');
    if (found === null) return '';
    return found === 0 ? 'and found nothing' : `and got ${countWord(found)} back`;
  }
  if (action === 'context_pack') {
    const found = detailCount(event, 'result_count');
    if (found === null) return '';
    if (found === 0) return 'and found nothing';
    return `with ${found === 1 ? 'one memory' : `${countWord(found)} memories`}`;
  }
  if (action === 'reflect') {
    const kept = detailCount(event, 'persisted_count');
    if (kept === null) return '';
    return kept === 0 ? 'and kept nothing' : `and kept ${countOf(kept, 'note')}`;
  }
  if (action.endsWith('_review')) return HELD_BACK[event.policy_reason ?? ''] ?? '';
  return '';
}

const AGENTS: Record<string, string> = {
  'claude-code': 'Claude Code',
  codex: 'Codex',
  cursor: 'Cursor',
};

/** "claude-code" and "agent:codex" by the names their makers use. */
export function agentName(agent: string): string {
  const name = agent.replace(/^agent:/, '');
  return AGENTS[name.toLowerCase()] ?? name;
}

export function captureHref(id: string): string {
  return `/memory/captures?id=${encodeURIComponent(id)}`;
}

/** A title that ends its own sentence, made to sit inside another. */
function titleInline(title: string): string {
  return title.trim().replace(/[.,;:]+$/, '');
}

// These name notes, not graph records, among what they made.
const NOTE_ACTIONS = new Set(['remember', 'recall', 'inspect', 'blame']);

function linksTo(ids: string[], isNote: (id: string) => boolean): TimelineLink[] {
  return [...new Set(ids)].map(id => ({
    id,
    href: isNote(id) ? recordHref(id) : `/entities/${encodeURIComponent(id)}`,
  }));
}

function entryFromEvent(
  event: MemoryAuditEvent,
  notes: Map<string, RawCaptureSummary>,
  here: string | undefined
): TimelineEntry {
  const phrase = phraseFor(event);
  const ids = [...event.derived_ids, ...event.source_ids];
  const note = ids.map(id => notes.get(id)).find(Boolean);
  const agent = event.details.agent_id;
  const becameMemory = phrase.after === 'into a memory' ? event.derived_ids[0] : undefined;

  let subject: TimelineEntry['subject'] = null;
  if (phrase.thing) {
    if (here && ids.includes(here)) {
      subject = { words: 'this note', href: null, named: false };
    } else if (note) {
      subject = { words: titleInline(note.title), href: captureHref(note.id), named: true };
    } else {
      const unread = event.policy_allowed !== false ? event.source_ids[0] : undefined;
      subject = {
        words: phrase.thing,
        href: becameMemory
          ? `/entities/${encodeURIComponent(becameMemory)}`
          : unread
            ? recordHref(unread)
            : null,
        named: false,
      };
    }
  }

  return {
    id: event.id,
    at: event.created_at && utcTime(event.created_at),
    tone: phrase.tone,
    automatic: Boolean(phrase.automatic),
    userId: event.user_id,
    agent: typeof agent === 'string' && agent ? agentName(agent) : null,
    scope: scopeFrom(event.memory_scope),
    before:
      event.source_surface === 'sibylnet_distill' && baseAction(event.action) === 'reflect'
        ? 'went over a message thread'
        : phrase.before,
    subject,
    after: [phrase.after, outcomeOf(event)].filter(Boolean).join(' '),
    kind: note ? captureKind(note) : null,
    times: 1,
    from: linksTo(event.source_ids, () => true),
    made: linksTo(
      event.derived_ids,
      id => notes.has(id) || NOTE_ACTIONS.has(baseAction(event.action))
    ),
    event,
  };
}

function entryFromCapture(capture: RawCaptureSummary): TimelineEntry {
  const reviewed = capture.capture_surface === 'reflection_candidate';
  return {
    id: `note-${capture.id}`,
    at: utcTime(capture.created_at),
    tone: 'saved',
    automatic: reviewed || !capture.created_by_user_id,
    userId: capture.created_by_user_id,
    agent: null,
    scope: captureScope(capture),
    before: reviewed
      ? 'noticed'
      : capture.capture_surface === 'source_import'
        ? 'imported'
        : 'saved',
    subject: { words: titleInline(capture.title), href: captureHref(capture.id), named: true },
    after: reviewed ? 'while going over a session' : '',
    kind: captureKind(capture),
    times: 1,
    from: [],
    made: linksTo([capture.id], () => true),
    event: null,
  };
}

function when(entry: TimelineEntry): number {
  const time = entry.at ? Date.parse(entry.at) : Number.NaN;
  return Number.isNaN(time) ? 0 : time;
}

/**
 * Everything that happened, newest first. A note and the record of saving it
 * are one thing, so a note only speaks for itself when no record mentions it.
 */
export function buildTimeline({
  events,
  captures,
  here,
}: {
  events: MemoryAuditEvent[];
  captures: RawCaptureSummary[];
  /** The note whose own page this is, which then needs no name. */
  here?: string;
}): TimelineEntry[] {
  const notes = new Map(captures.map(capture => [capture.id, capture]));
  const recorded = new Set(
    events
      .filter(event => event.action === 'memory.remember')
      .flatMap(event => [...event.derived_ids, ...event.source_ids])
  );
  return [
    ...events.map(event => entryFromEvent(event, notes, here)),
    ...[...notes.values()].filter(({ id }) => !recorded.has(id)).map(entryFromCapture),
  ].sort((a, b) => when(b) - when(a));
}

function sameThing(a: TimelineEntry, b: TimelineEntry): boolean {
  return (
    a.userId === b.userId &&
    a.agent === b.agent &&
    a.automatic === b.automatic &&
    a.tone === b.tone &&
    a.before === b.before &&
    a.subject?.words === b.subject?.words &&
    a.subject?.href === b.subject?.href &&
    (a.at && activityDayKey(a.at)) === (b.at && activityDayKey(b.at))
  );
}

/** Folds the same thing done again and again on one day into one row with a count. */
export function foldRepeats(entries: TimelineEntry[]): TimelineEntry[] {
  const folded: TimelineEntry[] = [];
  for (const entry of entries) {
    const last = folded.at(-1);
    if (last && sameThing(last, entry)) {
      folded[folded.length - 1] = {
        ...last,
        times: last.times + entry.times,
        // Each time may have ended differently.
        after: last.after === entry.after ? last.after : '',
      };
    } else {
      folded.push(entry);
    }
  }
  return folded;
}

const DAY_MS = 24 * 60 * 60 * 1000;

/** The line at the top of the page: what came in this past day, or who has been reading. */
export function activityHeadline(entries: TimelineEntry[], now: number): string {
  const recent = entries.filter(entry => now - when(entry) < DAY_MS);
  const saved = recent.filter(entry => entry.tone === 'saved').length;
  const read = recent.filter(entry => entry.tone === 'read').length;
  if (saved > 0) return `${countOf(saved, 'thing')} came in since yesterday.`;
  if (read > 0) return `${countOf(read, 'read')} since yesterday.`;
  return entries.length === 0 ? 'nothing yet.' : 'quiet since yesterday.';
}

const SAME_MOMENT_MS = 60_000;

/**
 * One note's own history. Corrections are kept twice, in the audit log and on
 * the note itself; only the note keeps the reason someone gave, so the two
 * records of one correction are put back together here.
 */
export function noteHistory(source: MemorySourceInspectResponse): MemoryAuditEvent[] {
  const events = source.recent_audit_events.map(event => ({ ...event }));
  const known = new Set(events.map(({ id }) => id));

  source.correction_history.forEach((record, index) => {
    const auditId = typeof record.audit_event_id === 'string' ? record.audit_event_id : null;
    if (auditId && known.has(auditId)) return;
    const action = typeof record.action === 'string' ? record.action : 'correction';
    const at = typeof record.created_at === 'string' ? record.created_at : null;
    const twin = auditId
      ? undefined
      : events.find(
          event =>
            event.action.endsWith(`.${action}`) &&
            event.created_at !== null &&
            at !== null &&
            Math.abs(Date.parse(utcTime(event.created_at)) - Date.parse(utcTime(at))) <
              SAME_MOMENT_MS
        );
    if (twin) {
      twin.details = { ...twin.details, reason: record.reason };
      return;
    }
    events.push({
      id: auditId ?? `correction-${index}`,
      organization_id: source.organization_id,
      user_id: typeof record.created_by_user_id === 'string' ? record.created_by_user_id : null,
      action: action.startsWith('memory.') ? action : `memory.correction.${action}`,
      memory_scope: source.memory_scope,
      scope_key: source.scope_key,
      project_id: source.project_id,
      source_surface: null,
      source_ids: [source.id],
      source_ids_truncated: null,
      derived_ids: [],
      derived_ids_truncated: null,
      policy_allowed: true,
      policy_reason: typeof record.policy_reason === 'string' ? record.policy_reason : null,
      details: { reason: record.reason },
      created_at: at,
    });
  });
  return events;
}
