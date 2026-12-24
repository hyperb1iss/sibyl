// =============================================================================
// Team Activity: windows, kinds, roles
// =============================================================================

import { entityIcon } from '@/components/ui/entity-icon';
import { type IconComponent, STATUS_ICONS } from '@/components/ui/icons';
import type { TeamActivityCounts, TeamActivityItem, TeamActivityWindow } from '@/lib/api/activity';
import { getEntityFill, getEntityLabel, isMemoryType } from './entities';
import { TASK_STATUS_CONFIG } from './tasks';

export const TEAM_ACTIVITY_WINDOWS: readonly TeamActivityWindow[] = ['24h', '7d', '30d'];
export const DEFAULT_TEAM_ACTIVITY_WINDOW: TeamActivityWindow = '7d';
/** The server caps the feed at this many items. */
export const TEAM_ACTIVITY_RECENT_LIMIT = 100;

export const TEAM_ACTIVITY_WINDOW_CONFIG: Record<
  TeamActivityWindow,
  { label: string; phrase: string }
> = {
  '24h': { label: '24 hours', phrase: 'the last 24 hours' },
  '7d': { label: '7 days', phrase: 'the last 7 days' },
  '30d': { label: '30 days', phrase: 'the last 30 days' },
};

export function isTeamActivityWindow(value: string | null): value is TeamActivityWindow {
  return value !== null && (TEAM_ACTIVITY_WINDOWS as readonly string[]).includes(value);
}

type TeamActivityCountKey = keyof TeamActivityCounts;

const COUNT_KEYS: readonly TeamActivityCountKey[] = [
  'captures',
  'tasks_completed',
  'tasks_created',
  'decisions',
  'notes',
  'procedures',
  'other',
];

export function teamActivityTotal(counts: TeamActivityCounts): number {
  return COUNT_KEYS.reduce((sum, key) => sum + (counts[key] ?? 0), 0);
}

interface ActivityLook {
  /** What leads the row: "decision", "gotcha", "done". */
  label: string;
  icon: IconComponent;
  /** Solid block color with its own text color. */
  fill: string;
  /** What the person did with it: "Ada saved 12 decisions". */
  verb: string;
  noun: string;
}

/** How one thing somebody did looks and reads. Memories wear the color of their kind. */
export function activityLook(item: Pick<TeamActivityItem, 'kind' | 'entity_type'>): ActivityLook {
  switch (item.kind) {
    case 'task_created':
      return {
        label: 'new task',
        icon: entityIcon('task'),
        fill: getEntityFill('task'),
        verb: 'opened',
        noun: 'task',
      };
    case 'task_completed':
      return {
        label: 'done',
        icon: STATUS_ICONS.done,
        fill: TASK_STATUS_CONFIG.done.bgClass,
        verb: 'finished',
        noun: 'task',
      };
    case 'capture':
      return memoryLook('raw_memory');
    case 'decision':
    case 'note':
    case 'procedure':
      return memoryLook(item.kind);
    default:
      return item.entity_type
        ? memoryLook(item.entity_type)
        : { ...memoryLook('concept'), label: 'memory', noun: 'memory' };
  }
}

function memoryLook(type: string): ActivityLook {
  const label = getEntityLabel(type);
  return {
    label,
    icon: entityIcon(type),
    fill: getEntityFill(type),
    verb: isMemoryType(type) ? 'saved' : 'added',
    noun: label,
  };
}

const ROLE_WORDS: Record<string, string> = {
  owner: 'owner',
  admin: 'admin',
  viewer: 'can only read',
};

/** What sets someone's role apart, or null for an ordinary member. */
export function roleWords(role: string): string | null {
  return ROLE_WORDS[role] ?? null;
}

const WEEK_MS = 7 * 24 * 60 * 60 * 1000;

/**
 * "5m ago" for the last week, then a short date. Activity older than a week
 * reads better as "Sep 12" than as a full timestamp.
 */
export function formatActivityTime(iso: string, now: number = Date.now()): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return '';
  const seconds = Math.max(0, Math.floor((now - then) / 1000));
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  if (now - then < WEEK_MS) return `${Math.floor(seconds / 86400)}d ago`;
  return new Date(then).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

/** "Today", "Yesterday", or "Mon, Oct 6", in the viewer's local time. */
export function formatActivityDay(iso: string, now: number = Date.now()): string {
  const day = startOfLocalDay(new Date(iso));
  const today = startOfLocalDay(new Date(now));
  const diffDays = Math.round((today - day) / 86_400_000);
  if (diffDays === 0) return 'Today';
  if (diffDays === 1) return 'Yesterday';
  return new Date(iso).toLocaleDateString('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
  });
}

/** Local calendar-day key for grouping, e.g. "2026-10-08". */
export function activityDayKey(iso: string): string {
  const date = new Date(iso);
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  return `${date.getFullYear()}-${month}-${day}`;
}

function startOfLocalDay(date: Date): number {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}
