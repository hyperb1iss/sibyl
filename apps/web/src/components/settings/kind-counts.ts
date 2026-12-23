import { getEntityLabel } from '@/lib/constants/entities';

export interface KindCount {
  /** A kind to take the block's color from. */
  type: string;
  label: string;
  count: number;
}

function plural(label: string): string {
  if (label === 'person') return 'people';
  if (/[^aeiou]y$/.test(label)) return `${label.slice(0, -1)}ies`;
  return /(s|x|ch|sh)$/.test(label) ? `${label}es` : `${label}s`;
}

/** What is stored, most of it first. Kinds that share a name are one line, empty ones none. */
export function kindCounts(counts: Record<string, number>): KindCount[] {
  const byLabel = new Map<string, KindCount>();
  for (const [type, count] of Object.entries(counts)) {
    if (count <= 0) continue;
    const label = getEntityLabel(type);
    const entry = byLabel.get(label);
    if (entry) entry.count += count;
    else byLabel.set(label, { type, label, count });
  }
  return [...byLabel.values()]
    .map(kind => ({ ...kind, label: kind.count === 1 ? kind.label : plural(kind.label) }))
    .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
}
