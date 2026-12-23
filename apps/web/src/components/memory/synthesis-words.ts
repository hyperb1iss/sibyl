import type { SynthesisGap, SynthesisOutputType, SynthesisSourcePack } from '@/lib/api/memory';
import { recordHref } from './memory-words';

export const DOCUMENT_KINDS: Record<SynthesisOutputType, string> = {
  documentation: 'documentation',
  report: 'report',
  briefing: 'briefing',
  roadmap: 'roadmap',
  release_notes: 'release notes',
  audit_packet: 'audit packet',
  handbook: 'handbook',
  custom: 'something else',
};

/** Every memory the sections draw on, each counted once. */
export function sourceIdsOf(packs: SynthesisSourcePack[]): string[] {
  return [...new Set(packs.flatMap(pack => pack.source_ids))];
}

/** How many of them only their author can read. */
export function privateSourceCount(packs: SynthesisSourcePack[]): number {
  return new Set(
    packs
      .flatMap(pack => pack.sources)
      .filter(({ metadata }) => (metadata.memory_scope ?? metadata.visibility) === 'private')
      .map(({ id }) => id)
  ).size;
}

/** What a section is missing, said once however many ways the server found it. */
export function gapSentences(gaps: SynthesisGap[]): string[] {
  const sentences = gaps.map(gap => {
    switch (gap.reason) {
      case 'no_source_supports_requested_section':
      case 'no_materialized_sources':
      case 'no_citable_sources':
        return `Nothing in memory covers "${gap.title}" yet.`;
      case 'required_source_ids_not_found':
        return `"${gap.title}" asks for a source that isn't there, or that you can't read.`;
      case 'missing_freshness_metadata':
        return `"${gap.title}" uses memories that don't say when they were saved.`;
      case 'unresolved_claim':
        return `Nobody has settled this yet: ${gap.query}`;
      default:
        return `Something is missing from "${gap.title}".`;
    }
  });
  return [...new Set(sentences)];
}

const CORRECTED: Record<string, string> = {
  duplicate_of_source_id: 'they repeat another one',
  lifecycle_contested: 'someone marked them wrong or out of date',
  lifecycle_superseded: 'a newer one replaced them',
  mark_duplicate: 'they repeat another one',
  mark_stale: 'someone marked them out of date',
  mark_wrong: 'someone marked them wrong',
  superseded_by_source_id: 'a newer one replaced them',
};

/** What was kept out of the document on purpose, and why. */
export function leftOutSentences(packs: SynthesisSourcePack[]): string[] {
  const why = packs
    .flatMap(pack => Object.keys(pack.correction_reasons))
    .map(reason => CORRECTED[reason] ?? 'someone corrected them');
  if (packs.some(pack => pack.hidden_count > 0)) {
    why.push("you can't read them, or they are no longer current");
  }
  return [
    ...[...new Set(why)].map(reason => `Some memories were left out because ${reason}.`),
    ...(packs.some(pack => pack.redaction_count > 0)
      ? ['Some are named but not quoted, because their words are hidden.']
      : []),
  ];
}

const BOOKKEEPING =
  /^(Run|Output type|Audience|Verification|Sources|Hidden context omitted|Redacted source previews|Corrected sources omitted|Freshness): ?/;

function linkText(name: string): string {
  return name.replace(/([\\[\]*_`])/g, '\\$1');
}

/** Splits a quote from the title it opens with, or that was cut out of it. */
function titled(name: string, quote: string): { title: string; rest: string } {
  const cut = name.replace(/\s*(\.\.\.|\u2026)$/, '');
  if (!quote.startsWith(cut)) return { title: name, rest: quote };
  if (cut === name) return { title: name, rest: quote.slice(name.length).trim() };
  const sentence = /^.*?[.!?](?=\s|$)/.exec(quote)?.[0] ?? quote;
  return { title: sentence, rest: quote.slice(sentence.length).trim() };
}

/**
 * The written document as a person reads it: no run IDs, hashes or counts, and
 * each source linked by its name instead of its ID.
 */
export function forReading(markdown: string, packs: SynthesisSourcePack[]): string {
  const sources = new Map(packs.flatMap(pack => pack.sources).map(source => [source.id, source]));
  const lines: string[] = [];
  let inGaps = false;

  for (const line of markdown.split('\n')) {
    if (/^#{1,2} /.test(line)) inGaps = line === '## Verification Gaps';
    if (inGaps || line.startsWith('# ') || BOOKKEEPING.test(line)) continue;

    const cited = /^- (.*) \[([^\]]+)\]$/.exec(line);
    const source = cited && sources.get(cited[2]);
    if (source && cited[1].startsWith(source.name)) {
      const said = cited[1].slice(source.name.length).replace(/^: /, '');
      const { title, rest } = titled(source.name, said);
      const stop = rest && !/[.!?:]$/.test(title) ? '.' : '';
      lines.push(
        `- **[${linkText(title)}](${recordHref(source.id)})**${stop}${rest && ` ${rest}`}`
      );
      continue;
    }
    lines.push(
      line.replace(/\[([^\]]+)\](?!\()/g, (whole, id: string) => {
        const named = sources.get(id);
        return named ? `([${linkText(named.name)}](${recordHref(id)}))` : whole;
      })
    );
  }
  return lines
    .join('\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}
