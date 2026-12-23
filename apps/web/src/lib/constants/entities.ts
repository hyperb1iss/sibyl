// =============================================================================
// Entity Types & Styling
// =============================================================================

// Entity types supported by Sibyl
export const ENTITY_TYPES = [
  'pattern',
  'rule',
  'template',
  'guide',
  'tool',
  'language',
  'topic',
  'episode',
  'procedure',
  'knowledge_source',
  'config_file',
  'slash_command',
  'task',
  'project',
  'epic',
  'team',
  'error_pattern',
  'milestone',
  'source',
  'document',
  'note',
  'concept', // Generic extracted entities
  'file', // File paths
  'function', // Functions/methods
  'decision',
  'plan',
  'idea',
  'claim',
  'preference',
  'person',
  'place',
  'event',
  'session',
  'domain',
  'artifact',
] as const;

export type EntityType = (typeof ENTITY_TYPES)[number];

/** Records of the work itself, as opposed to what was learned doing it. */
const WORK_TYPES = new Set(['task', 'project', 'epic', 'milestone', 'team', 'plan', 'session']);

/** Whether a kind is something learned: a decision, a gotcha, a how-to. */
export function isMemoryType(type: string): boolean {
  return !WORK_TYPES.has(type);
}

/** How many memories a set of per-kind counts holds. */
export function countMemories(counts: Record<string, number>): number {
  return Object.entries(counts).reduce(
    (total, [type, count]) => (isMemoryType(type) ? total + count : total),
    0
  );
}

/** The hues a kind of memory can wear. Magenta is reserved for selection. */
type EntityHue =
  'violet' | 'coral' | 'sky' | 'amber' | 'lilac' | 'green' | 'yellow' | 'cyan' | 'orange';

// Kinds that do the same job share a hue, so color answers "what sort of thing
// is this" at a glance and the label says exactly which.
const ENTITY_HUES: Record<EntityType, EntityHue> = {
  pattern: 'violet',
  rule: 'coral',
  error_pattern: 'coral',
  template: 'sky',
  guide: 'sky',
  procedure: 'sky',
  slash_command: 'sky',
  tool: 'amber',
  language: 'amber',
  topic: 'lilac',
  episode: 'lilac',
  note: 'lilac',
  concept: 'lilac',
  knowledge_source: 'green',
  source: 'green',
  document: 'green',
  file: 'green',
  config_file: 'green',
  function: 'green',
  task: 'yellow',
  milestone: 'yellow',
  project: 'cyan',
  epic: 'orange',
  team: 'orange',
  decision: 'cyan',
  plan: 'sky',
  idea: 'amber',
  claim: 'lilac',
  preference: 'amber',
  person: 'orange',
  place: 'orange',
  event: 'yellow',
  session: 'lilac',
  domain: 'lilac',
  artifact: 'green',
};

// Said the way a person would say it, where the type's own name is jargon.
const ENTITY_LABELS: Record<string, string> = {
  episode: 'learning',
  error_pattern: 'gotcha',
  procedure: 'how-to',
  claim: 'fact',
  knowledge_source: 'source',
  raw_memory: 'capture',
};

/** What to call a kind of memory on screen: "gotcha", "how-to", "slash command". */
export function getEntityLabel(type: string): string {
  return ENTITY_LABELS[type] ?? type.replace(/_/g, ' ');
}

const DEFAULT_HUE: EntityHue = 'lilac';

const HUE_HEX: Record<EntityHue, string> = {
  violet: '#9d78ff',
  coral: '#ff6ac1',
  sky: '#3aa9f5',
  amber: '#ffd166',
  lilac: '#d3c6ff',
  green: '#50fa7b',
  yellow: '#f1fa8c',
  cyan: '#80ffea',
  orange: '#ffb86c',
};

// The same hues in shadow: a shift in hue as well as lightness, so a facet
// turned away from the light stays saturated instead of going gray.
const HUE_SHADE: Record<EntityHue, string> = {
  violet: '#4a17b8',
  coral: '#a3117a',
  sky: '#1b3fb5',
  amber: '#f0563c',
  lilac: '#7a5fd0',
  green: '#0a8f6b',
  yellow: '#f08a24',
  cyan: '#0b8f9c',
  orange: '#d63a6a',
};

// Solid block with ink text. Written out in full: Tailwind only emits classes
// it can find as exact strings in source.
const HUE_FILL: Record<EntityHue, string> = {
  violet: 'bg-fill-violet text-fill-ink',
  coral: 'bg-fill-coral text-fill-ink',
  sky: 'bg-fill-sky text-fill-ink',
  amber: 'bg-fill-amber text-fill-ink',
  lilac: 'bg-fill-lilac text-fill-ink',
  green: 'bg-fill-green text-fill-ink',
  yellow: 'bg-fill-yellow text-fill-ink',
  cyan: 'bg-fill-cyan text-fill-ink',
  orange: 'bg-fill-orange text-fill-ink',
};

function entityHue(type: string): EntityHue {
  return ENTITY_HUES[type as EntityType] ?? DEFAULT_HUE;
}

// Fill colors as hex, for canvases that cannot read CSS variables.
export const ENTITY_COLORS = Object.fromEntries(
  ENTITY_TYPES.map(type => [type, HUE_HEX[ENTITY_HUES[type]]])
) as Record<EntityType, string>;

// Default color for unknown entity types
export const DEFAULT_ENTITY_COLOR = '#8b85a0';

// Entity icons - visual identity for each type (Unicode symbols, no emojis)
export const ENTITY_ICONS: Record<EntityType, string> = {
  pattern: '◈',
  rule: '⚡',
  template: '◇',
  guide: '§',
  tool: '⚙',
  language: '⟨⟩',
  topic: '●',
  episode: '◉',
  procedure: '⇶',
  knowledge_source: '▤',
  config_file: '⚙',
  slash_command: '/',
  task: '☐',
  project: '◆',
  epic: '◈',
  team: '⚑',
  error_pattern: '⚠',
  milestone: '◎',
  source: '⊕',
  document: '▤',
  note: '✎',
  concept: '○', // Generic entity
  file: '▢', // File
  function: 'ƒ', // Function
  decision: '◆',
  plan: '▷',
  idea: '✧',
  claim: '∴',
  preference: '♥',
  person: '☺',
  place: '⌖',
  event: '◷',
  session: '◌',
  domain: '⬡',
  artifact: '▣',
};

// Get the canvas color for any entity type (with fallback)
export function getEntityColor(type: string): string {
  return ENTITY_COLORS[type as EntityType] ?? DEFAULT_ENTITY_COLOR;
}

/** The kind's solid fill as hex, unknown kinds included. */
export function getEntityHex(type: string): string {
  return HUE_HEX[entityHue(type)];
}

/** The kind's fill in shadow, for drawing it as a lit surface. */
export function getEntityShade(type: string): string {
  return HUE_SHADE[entityHue(type)];
}

/** Classes for a solid block in this kind's color, text included. */
export function getEntityFill(type: string): string {
  return HUE_FILL[entityHue(type)];
}

/**
 * The kind's color as text, an icon or a thin mark, tuned per theme.
 * For a solid block with text on it use `getEntityFill`.
 */
export function getEntityColorVar(type: string): string {
  return `var(--sc-${entityHue(type)})`;
}

/** The page for one thing in the graph. */
export function entityHref(id: string, type: string): string {
  if (type === 'task') return `/tasks/${id}`;
  if (type === 'project') return `/projects/${id}`;
  if (type === 'epic') return `/epics/${id}`;
  if (type === 'source') return `/sources/${id}`;
  return `/entities/${id}`;
}
