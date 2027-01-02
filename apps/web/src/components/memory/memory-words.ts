import type { Entity } from '@/lib/api/graph';
import type { RawCaptureSummary } from '@/lib/api/memory';
import { getEntityFill, getEntityLabel } from '@/lib/constants/entities';

const READERS: Record<string, { short: string; who: string }> = {
  private: { short: 'only one person', who: 'only the person who saved it' },
  delegated: { short: 'one agent', who: 'the agent it was handed to' },
  project: { short: 'a project', who: 'everyone on the project' },
  team: { short: 'a team', who: 'everyone on the team' },
  organization: { short: 'everyone', who: 'everyone here' },
  shared: { short: 'shared the old way', who: 'nobody: this way of sharing was retired' },
  public: { short: 'anyone', who: 'anyone' },
};

/** Who a scope lets in, short enough for a button: "a project". */
export function readersShort(scope: string): string {
  return READERS[scope]?.short ?? scope.replace(/_/g, ' ');
}

/** Who can read something kept in a scope, as the end of a sentence. */
export function readersOf(scope: string | null | undefined): string | null {
  if (!scope) return null;
  return READERS[scope]?.who ?? scope.replace(/_/g, ' ');
}

const SURFACES: Record<string, string> = {
  api: 'the API',
  cli: 'the command line',
  dashboard: 'this app',
  mcp: 'an agent',
  memory_share: 'being shared',
  migration: 'a migration',
  operational_experience: "an agent's run",
  reflection: "Sibyl's own review",
  reflection_candidate: "Sibyl's own review",
  reflection_source: 'a session',
  sibylnet: 'a message',
  sibylnet_distill: 'a message thread',
  source_import: 'an import',
  synthesis_artifact: 'a written document',
  web: 'this app',
};

/** Where a note came in, as the end of "came from ...". */
export function cameFrom(surface: string): string {
  return SURFACES[surface] ?? surface.replace(/_/g, ' ');
}

/** The kind a raw note was saved as. The API calls every private one a raw memory. */
export function captureKind(capture: Pick<RawCaptureSummary, 'entity_type' | 'metadata'>): string {
  const saidKind = capture.metadata.remember_kind;
  if (capture.entity_type === 'raw_memory' && typeof saidKind === 'string' && saidKind) {
    return saidKind;
  }
  return capture.entity_type;
}

export function captureLabel(capture: Pick<RawCaptureSummary, 'entity_type' | 'metadata'>): string {
  return getEntityLabel(captureKind(capture));
}

/** What a note says beyond its title, or null when the title is all of it. */
export function textAfterTitle(title: string, text: string): string | null {
  const full = text.trim();
  const heading = title.trim();
  if (!heading || !full.startsWith(heading)) return full || null;
  const rest = full.slice(heading.length);
  // A title cut out of the middle of a sentence is not a heading; keep the lot.
  if (rest && !/^\s*\n/.test(rest)) return full;
  return rest.trim() || null;
}

/** An older stored text may have a UTC time without a zone; a browser would read it as local. */
export function utcTime(iso: string): string {
  return /(z|[+-]\d{2}:?\d{2})$/i.test(iso) ? iso : `${iso}Z`;
}

// Graph records carry their kind in the ID, like decision_283bb4dff9c1. Notes have bare ones.
const GRAPH_ID = /^[a-z]+(_[a-z]+)*_[0-9a-f][0-9a-f-]{11,}$/;

/** Whether an ID names something in the graph rather than a raw note. */
export function isGraphId(id: string): boolean {
  return id.startsWith('graph_entity:') || GRAPH_ID.test(id);
}

/** The page for a record someone cites, which may say in front of the ID what it is. */
export function recordHref(id: string): string {
  const bare = id.replace(/^(graph_entity|raw_capture):/, '');
  return `${isGraphId(id) ? '/entities' : '/memory/sources'}/${encodeURIComponent(bare)}`;
}

/** Stands in for the title of a note whose words were deleted or hidden. */
export const HIDDEN_TITLE = 'the words are hidden.';

/** What to call a raw note. The server leaves out a title whose words are gone. */
export function captureTitle(capture: { title: string; content_redacted?: boolean }): string {
  return capture.content_redacted ? HIDDEN_TITLE : capture.title;
}

/** The block a raw note is drawn on: its kind's color, or slate once its words are gone. */
export function captureFill(
  capture: Parameters<typeof captureKind>[0] & { content_redacted?: boolean }
): string {
  return capture.content_redacted
    ? 'bg-fill-slate text-fill-paper'
    : getEntityFill(captureKind(capture));
}

/** The note a memory was saved from. Agents recall that too, so deleting a memory means deleting it. */
export function noteBehind(memory: Entity | undefined): string | null {
  const id = memory?.metadata?.raw_memory_id;
  return typeof id === 'string' && id ? id : null;
}
