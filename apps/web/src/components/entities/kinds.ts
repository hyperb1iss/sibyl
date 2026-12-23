import { getEntityLabel, isMemoryType } from '@/lib/constants/entities';

export interface KindCount {
  kind: string;
  count: number;
}

/** Splits per-kind counts into what was learned and the work itself, biggest first. */
export function splitKinds(counts: Record<string, number>): {
  memories: KindCount[];
  work: KindCount[];
} {
  const kinds = Object.entries(counts)
    .filter(([, count]) => count > 0)
    .map(([kind, count]) => ({ kind, count }))
    .sort((a, b) => b.count - a.count || a.kind.localeCompare(b.kind));
  return {
    memories: kinds.filter(({ kind }) => isMemoryType(kind)),
    work: kinds.filter(({ kind }) => !isMemoryType(kind)),
  };
}

/** "gotchas", "how-tos", "people". */
export function pluralKind(kind: string): string {
  const label = getEntityLabel(kind);
  if (label === 'person') return 'people';
  if (/[^aeiou]y$/.test(label)) return `${label.slice(0, -1)}ies`;
  if (/(s|x|z|ch|sh)$/.test(label)) return `${label}es`;
  return `${label}s`;
}

/** "12 gotchas", "1 plan", "2,048 facts". */
export function countOfKind(kind: string, count: number): string {
  return `${count.toLocaleString('en-US')} ${count === 1 ? getEntityLabel(kind) : pluralKind(kind)}`;
}
