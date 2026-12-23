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

export interface MemoryText {
  /** Short enough to set large on the memory's own color. */
  lead: string | null;
  /** Everything longer, or anything with structure, for the reading surface. */
  body: string | null;
}

const LEAD_LENGTH = 420;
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
