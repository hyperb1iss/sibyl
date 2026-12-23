import { countWord } from '@/components/home/home-format';

function countIn(metadata: Record<string, unknown>, key: string): number {
  const value = Number(metadata[key]);
  return Number.isFinite(value) && value > 0 ? value : 0;
}

function times(count: number): string {
  if (count === 1) return 'once';
  if (count === 2) return 'twice';
  return `${countWord(count)} times`;
}

/** How agents have used a memory, as sentences; null when nothing is known. */
export function usageSentence(metadata: Record<string, unknown>): string | null {
  if (metadata.retrieval_count === undefined && metadata.citation_count === undefined) return null;
  const recalled = countIn(metadata, 'retrieval_count');
  const helped = countIn(metadata, 'citation_count');
  const misled = countIn(metadata, 'misled_count');
  const sentences = [
    recalled > 0
      ? `recalled ${times(recalled)}`
      : helped + misled === 0
        ? 'not recalled yet'
        : null,
    helped > 0 ? `helped ${times(helped)}` : null,
    misled > 0 ? `led someone wrong ${times(misled)}` : null,
  ].filter((part): part is string => part !== null);
  return sentences.join(', ');
}
