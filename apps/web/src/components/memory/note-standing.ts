import type { MemorySourceInspectResponse } from '@/lib/api/memory';
import { CORRECTIONS } from './correction-actions';

const FLAGS: [flag: string, sentence: string][] = [
  ['redacted', 'Blacked out. Agents no longer see it.'],
  ['hidden', 'Hidden. Agents no longer recall it.'],
  ['sensitive', 'Marked sensitive. Agents no longer recall it.'],
];

const STATES: Record<string, string> = {
  archived: 'Set aside. Agents no longer recall it.',
  contested: 'Marked as unreliable. Agents no longer recall it.',
  deleted: 'Deleted. Agents no longer see it.',
  superseded: 'Replaced by another note. Agents no longer recall it.',
};

const CONTESTED: Record<string, string> = {
  mark_duplicate: 'Marked a repeat of another note. Agents no longer recall it.',
  mark_stale: 'Marked out of date. Agents no longer recall it.',
  mark_wrong: 'Marked wrong. Agents no longer recall it.',
};

/** Where a note stands once someone corrected it, or null while nothing is amiss. */
export function noteStanding(source: MemorySourceInspectResponse): string | null {
  const { state, flags, action } = source.lifecycle;
  if (state === 'deleted') return STATES.deleted;
  const flagged = Array.isArray(flags) && FLAGS.find(([flag]) => flags.includes(flag));
  if (flagged) return flagged[1];
  if (state === 'contested' && typeof action === 'string' && CONTESTED[action]) {
    return CONTESTED[action];
  }
  return typeof state === 'string' ? (STATES[state] ?? null) : null;
}

const FINDINGS: Record<string, string> = {
  claim: 'It states a fact',
  contradiction: 'It disagrees with another note',
  duplicate: 'It repeats another note',
  exception: "Sibyl couldn't work it out",
  stale: 'It may be out of date',
  supersession: 'A newer note may replace it',
};

export interface NoteFinding {
  id: string;
  text: string;
  reason: string | null;
  relatedIds: string[];
}

/**
 * What Sibyl noticed about a note by itself. Corrections leave a finding too,
 * but those are people's doing and already told in the note's history.
 */
export function noteFindings(source: MemorySourceInspectResponse): NoteFinding[] {
  const byPeople = new Set<unknown>(CORRECTIONS.map(({ action }) => action));
  return source.reflection_findings.flatMap((finding, index) => {
    if (byPeople.has(finding.action)) return [];
    const kind = String(finding.kind ?? '');
    const reason = typeof finding.reason === 'string' ? finding.reason : '';
    const related = Array.isArray(finding.related_source_ids) ? finding.related_source_ids : [];
    return {
      id: String(finding.id ?? index),
      text: FINDINGS[kind] ?? 'Sibyl noticed something',
      reason: reason && !/^[a-z]+(_[a-z]+)*$/.test(reason) ? reason : null,
      relatedIds: related.filter((id): id is string => typeof id === 'string' && id !== source.id),
    };
  });
}
