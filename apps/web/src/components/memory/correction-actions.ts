import type { MemoryCorrectionAction, MemoryCorrectionResponse } from '@/lib/api/memory';

export interface CorrectionChoice {
  action: MemoryCorrectionAction;
  /** What is the matter, or what to do, as the choice reads. */
  label: string;
  /** What the button that does it says. */
  verb: string;
  /** What the message afterwards says. */
  done: string;
  /** A second note this choice needs, and how to ask for it. */
  other?: { field: 'replacement_source_id' | 'duplicate_of_source_id'; label: string };
}

export const CORRECTIONS: CorrectionChoice[] = [
  { action: 'mark_wrong', label: "it's wrong", verb: 'mark it wrong', done: 'Marked wrong' },
  {
    action: 'mark_stale',
    label: "it's out of date",
    verb: 'mark it out of date',
    done: 'Marked out of date',
  },
  {
    action: 'mark_duplicate',
    label: 'it repeats another note',
    verb: 'mark it a repeat',
    done: 'Marked a repeat',
    other: { field: 'duplicate_of_source_id', label: 'which note does it repeat?' },
  },
  {
    action: 'supersede',
    label: 'another note replaces it',
    verb: 'replace it',
    done: 'Replaced',
    other: { field: 'replacement_source_id', label: 'which note replaces it?' },
  },
  {
    action: 'mark_sensitive',
    label: "it's sensitive",
    verb: 'mark it sensitive',
    done: 'Marked sensitive',
  },
  { action: 'hide', label: 'hide it from agents', verb: 'hide it', done: 'Hidden' },
  { action: 'redact', label: 'black out the words', verb: 'black it out', done: 'Blacked out' },
  { action: 'delete', label: 'delete it', verb: 'delete it', done: 'Deleted' },
  { action: 'restore', label: 'bring it back', verb: 'bring it back', done: 'Brought back' },
];

const REFUSALS: Record<string, string> = {
  duplicate_source_has_fewer_readers:
    "Somebody who can read this note can't read the one it repeats.",
  duplicate_source_not_found: "The note it repeats isn't here, or you can't read it.",
  duplicate_source_not_recallable: 'The note it repeats is hidden or retired itself.',
  duplicate_source_runs_out: 'The note it repeats expires, and this mark would stay.',
  duplicate_source_self_reference: 'That is this same note. Name the other one.',
  memory_source_not_found: "This note isn't here any more.",
  missing_duplicate_source: 'Say which note it repeats.',
  missing_replacement_source: 'Say which note replaces it.',
  nothing_to_restore: "This note isn't hidden, so there is nothing to bring back.",
  replacement_source_has_fewer_readers:
    "Somebody who can read this note can't read the one that replaces it.",
  replacement_source_not_found: "The note that replaces it isn't here, or you can't read it.",
  replacement_source_not_recallable: 'The note that replaces it is hidden or retired itself.',
  replacement_source_runs_out: 'The note that replaces it expires, and this mark would stay.',
  replacement_source_self_reference: 'That is this same note. Name the other one.',
};

/** Whether an earlier correction can be taken back. A deleted note only says so in its metadata. */
export function wasCorrected(state: unknown, flags: unknown): boolean {
  return (state ?? 'active') !== 'active' || (Array.isArray(flags) && flags.length > 0);
}

export const COPY_IS_LEFT = 'Whoever saved it may still have a private copy in captures.';

/** Which entries keep their old text, and the commands that show people the new one. */
export function whatStaysHidden({ recall_impact: impact }: MemoryCorrectionResponse): string {
  return impact.command_note ? `${impact.command_note}.` : '';
}

/** What a correction would do, one sentence per effect. */
export function previewSentences(preview: MemoryCorrectionResponse, copied = false): string[] {
  if (!preview.allowed) {
    return [REFUSALS[preview.reason] ?? "You don't have the rights to change this note."];
  }
  const comesBack = preview.recall_impact.excluded_from_recall === false;
  const { outdated_entity_ids: stayHidden } = preview.recall_impact;
  const leftOut = [preview.source_id, ...(Array.isArray(stayHidden) ? stayHidden : [])];
  const alsoTouched = preview.affected_derived_ids.filter(id => !leftOut.includes(id)).length;
  return [
    comesBack
      ? 'Agents can recall it again.'
      : 'Agents stop recalling it, and it stays out of anything written from memory.',
    alsoTouched > 0
      ? `So ${comesBack ? 'can' : alsoTouched === 1 ? 'does' : 'do'} the ${alsoTouched === 1 ? 'one thing' : `${alsoTouched.toLocaleString('en-US')} things`} made from it.`
      : '',
    whatStaysHidden(preview),
    copied && ['delete', 'redact'].includes(preview.action) ? COPY_IS_LEFT : '',
    comesBack ? '' : preview.reversible ? 'It can be brought back later.' : "This can't be undone.",
  ].filter(Boolean);
}

/** A note's ID, from the ID itself or from a link to the note. */
export function noteIdFrom(text: string): string | null {
  const given = text.trim();
  if (!given) return null;
  const linked = /[?&]id=([^&#]+)/.exec(given) ?? /\/memory\/sources\/([^/?#]+)/.exec(given);
  return linked ? decodeURIComponent(linked[1]) : given;
}
