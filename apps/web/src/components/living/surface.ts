/**
 * Reads a page an agent wrote: A2UI 1.0 messages, limited to our own catalog.
 *
 * Nothing in the text runs. A name that is not in the catalog, or a property
 * it does not take, is a problem to show the author and never something to
 * guess at. The messages carry a layout and what to look up, not the answers.
 */
export const CATALOG_ID = 'https://sibyl.ist/a2ui/catalog/v1';

const MAX_COMPONENTS = 60;
const ID = /^[\p{XID_Start}_][\p{XID_Continue}]*$/u;

export type Prop =
  | { type: 'text'; max: number; required?: true }
  | { type: 'number'; min: number; max: number }
  | { type: 'one'; of: readonly string[] }
  | { type: 'some'; of: readonly string[] }
  | { type: 'children'; required?: true };

export type Spec = Record<string, Record<string, Prop>>;

export interface Part {
  id: string;
  component: string;
  props: Record<string, unknown>;
}

export interface Surface {
  parts: Map<string, Part>;
  problems: string[];
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

/** What is wrong with a value, or null. */
function wrong(value: unknown, prop: Prop): string | null {
  switch (prop.type) {
    case 'text':
      if (typeof value !== 'string' || !value.trim()) return 'must be text';
      return value.length > prop.max ? `is longer than ${prop.max} characters` : null;
    case 'number':
      return typeof value === 'number' && value >= prop.min && value <= prop.max
        ? null
        : `must be a number from ${prop.min} to ${prop.max}`;
    case 'one':
      return prop.of.includes(value as string) ? null : `must be one of ${prop.of.join(', ')}`;
    case 'some':
      return Array.isArray(value) && value.length > 0 && value.every(v => prop.of.includes(v))
        ? null
        : `must be a list of ${prop.of.join(', ')}`;
    case 'children':
      return Array.isArray(value) && value.every(v => typeof v === 'string')
        ? null
        : 'must be a list of component ids';
  }
}

/** The messages in a document, or null when it is not an A2UI page at all. */
export function readMessages(content: string): Record<string, unknown>[] | null {
  if (!content.trimStart().startsWith('[')) return null;
  try {
    const messages: unknown = JSON.parse(content);
    if (!Array.isArray(messages) || !messages.every(isRecord)) return null;
    return messages.some(message => 'createSurface' in message) ? messages : null;
  } catch {
    return null;
  }
}

export function readSurface(messages: Record<string, unknown>[], spec: Spec): Surface {
  const parts = new Map<string, Part>();
  const problems: string[] = [];
  for (const message of messages) {
    if (message.version !== '1.0') problems.push('Every message needs "version": "1.0".');
    if (isRecord(message.createSurface) && message.createSurface.catalogId !== CATALOG_ID) {
      problems.push(`createSurface needs "catalogId": "${CATALOG_ID}".`);
    }
    const update = message.updateComponents;
    if (!isRecord(update) || !Array.isArray(update.components)) continue;
    for (const raw of update.components) {
      if (!isRecord(raw) || typeof raw.id !== 'string' || !ID.test(raw.id)) {
        problems.push('A component has no usable id. Use letters, digits and underscores.');
        continue;
      }
      const { id, component, ...props } = raw;
      const name = String(component);
      const shape = Object.hasOwn(spec, name) ? spec[name] : undefined;
      if (!shape) {
        problems.push(`${id}: there is no component called ${name}.`);
        continue;
      }
      for (const [key, value] of Object.entries(props)) {
        const prop = Object.hasOwn(shape, key) ? shape[key] : undefined;
        const trouble = prop ? wrong(value, prop) : `is not something ${name} takes`;
        if (trouble) {
          problems.push(`${id}: ${key} ${trouble}.`);
          delete props[key];
        }
      }
      for (const [key, prop] of Object.entries(shape)) {
        if ('required' in prop && !(key in props)) problems.push(`${id}: ${key} is missing.`);
      }
      parts.set(id, { id, component: name, props });
    }
  }
  if (parts.size > MAX_COMPONENTS)
    problems.push(`A page holds up to ${MAX_COMPONENTS} components.`);
  if (!parts.has('root')) problems.push('One component needs the id "root".');
  problems.push(...misplaced(parts));
  return { parts, problems };
}

/** Children that do not exist or sit in two places (a loop does), and parts nothing leads to. */
function misplaced(parts: Map<string, Part>): string[] {
  const problems: string[] = [];
  const placed = new Set(['root']);
  // A Set visits what is added while it is being read, so this walks down from the root.
  for (const id of placed) {
    for (const child of (parts.get(id)?.props.children as string[] | undefined) ?? []) {
      if (!parts.has(child)) problems.push(`${id}: there is no component with the id ${child}.`);
      else if (placed.has(child)) problems.push(`${child} is placed more than once.`);
      else placed.add(child);
    }
  }
  for (const id of parts.keys()) if (!placed.has(id)) problems.push(`${id} is not on the page.`);
  return problems;
}
