import type { SynthesisDepth, SynthesisOutputType } from '@/lib/api/memory';

/** A request someone can start from, and the finer choices that suit it. */
export interface SynthesisTemplate {
  id: string;
  title: string;
  text: string;
  fill: string;
  goal: string;
  outputType: SynthesisOutputType;
  depth: SynthesisDepth;
  audience: string;
  seedQuery: string;
  constraints: string;
}

export const TEMPLATES: SynthesisTemplate[] = [
  {
    id: 'architecture',
    title: 'how it works',
    text: 'The parts, how they talk and what limits them.',
    fill: 'bg-fill-violet',
    goal: 'How the system fits together: its parts, how data moves between them and what holds us back',
    outputType: 'documentation',
    depth: 'deep',
    audience: 'the engineering team',
    seedQuery: 'architecture overview system design',
    constraints: 'call out unresolved gaps\nprefer decisions over speculation',
  },
  {
    id: 'release',
    title: 'what shipped',
    text: 'New, changed and fixed, for the people who use it.',
    fill: 'bg-fill-coral',
    goal: 'What shipped in this release, for the people who use it',
    outputType: 'release_notes',
    depth: 'standard',
    audience: 'the people who use it',
    seedQuery: 'release notes user-facing changes',
    constraints: 'group by Added, Changed, Fixed',
  },
  {
    id: 'audit',
    title: 'the paper trail',
    text: 'Who decided what, on what evidence, and what changed since.',
    fill: 'bg-fill-sky',
    goal: 'The evidence behind our decisions: who decided what, and what changed since',
    outputType: 'audit_packet',
    depth: 'deep',
    audience: 'reviewers',
    seedQuery: 'audit evidence policy receipts',
    constraints: 'include policy reason codes\nlist freshness per source\ncall out any redactions',
  },
  {
    id: 'brief',
    title: 'catch me up',
    text: 'Where things stand, what is waiting and what to decide next.',
    fill: 'bg-fill-amber',
    goal: 'Where things stand, what is waiting and what to decide next',
    outputType: 'briefing',
    depth: 'brief',
    audience: 'someone coming back to this',
    seedQuery: 'recent decisions current state next steps',
    constraints: 'lead with the recommendation\nkeep it under 400 words',
  },
];
