const TRAILING_ELLIPSIS = /(\.{3}|\u2026)\s*$/;

/** True when the description adds nothing the content does not already say. */
export function descriptionRepeatsContent(
  description: string | null | undefined,
  content: string | null | undefined
): boolean {
  const body = content?.trim() ?? '';
  const preview = (description ?? '').trim().replace(TRAILING_ELLIPSIS, '').trim();
  if (!body || !preview) return false;
  return body === preview || body.startsWith(preview);
}

export interface EntityWords {
  name: string;
  summary: string;
  content: string;
}

/**
 * The fields a form changed. Sending only those leaves alone what somebody
 * else saved while the form was open. One text kept in both fields is written
 * to both, so the old words are left in neither. Something with no text of its
 * own holds its title there, and a new title takes that along. The whole text
 * goes with a new summary, because the server copies a task's summary over it
 * when the summary comes alone.
 */
export function editedWords(before: EntityWords, after: EntityWords, oneText: boolean) {
  const { content } = after;
  const renamed = after.name !== before.name;
  const rewritten = content !== before.content || (renamed && !before.content);
  const resummed = !oneText && after.summary !== before.summary;
  return {
    ...(renamed && { name: after.name }),
    ...(oneText
      ? rewritten && { description: content }
      : resummed && { description: after.summary }),
    ...((rewritten || resummed) && { content }),
  };
}

export interface MemoryText {
  /** Short enough to set large on the memory's own color. */
  lead: string | null;
  /** Everything longer, or anything with structure, for the reading surface. */
  body: string | null;
}

/** About two lines beside a title. A paragraph on a block of color is hard to read. */
const LEAD_LENGTH = 180;
const STRUCTURE = /\n\s*\n|^\s*([-*+]|\d+\.|#{1,6}|>|```|\|)\s?/m;

function isLead(text: string): boolean {
  return text.length <= LEAD_LENGTH && !STRUCTURE.test(text);
}

/** Decides what to set large and what to set for reading, saying nothing twice. */
export function memoryText(memory: {
  description?: string | null;
  content?: string | null;
}): MemoryText {
  const description = memory.description?.trim() || null;
  const content = memory.content?.trim() || null;
  if (!content) {
    return description && !isLead(description)
      ? { lead: null, body: description }
      : { lead: description, body: null };
  }
  if (isLead(content) && (!description || descriptionRepeatsContent(description, content))) {
    return { lead: content, body: null };
  }
  const summary =
    description && isLead(description) && !descriptionRepeatsContent(description, content);
  return { lead: summary ? description : null, body: content };
}
