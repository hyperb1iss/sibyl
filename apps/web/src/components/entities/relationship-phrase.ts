import type { RelatedEntitySummary } from '@/lib/api/graph';

// How a link reads from the page you are on to the thing it names, in each
// direction: "depends on Rotate the key", "needed by Rotate the key".
const PHRASES: Record<string, [outgoing: string, incoming: string]> = {
  ABOUT: ['about', 'topic of'],
  APPLIES_TO: ['applies to', 'has to follow'],
  ASSIGNED_TO: ['assigned to', 'working on'],
  BELONGS_TO: ['part of', 'includes'],
  BLOCKS: ['blocks', 'blocked by'],
  BREAKS: ['breaks', 'broken by'],
  CAPTURED_IN: ['captured in', 'captured'],
  CHILD_OF: ['page under', 'has the page'],
  CONFLICTS_WITH: ['conflicts with', 'conflicts with'],
  CONTAINS: ['includes', 'part of'],
  CONTRADICTS: ['contradicts', 'contradicted by'],
  CRAWLED_FROM: ['read from', 'has the page'],
  DECIDES: ['decides', 'decided by'],
  DEPENDS_ON: ['depends on', 'needed by'],
  DERIVED_FROM: ['came from', 'led to'],
  DOCUMENTED_IN: ['written up in', 'writes up'],
  ENABLES: ['makes possible', 'made possible by'],
  ENCOUNTERED: ['ran into', 'came up in'],
  FORKED_FROM: ['branched from', 'branched into'],
  IMPLEMENTED: ['built', 'built by'],
  INVOLVES: ['involves', 'involved in'],
  MEMBER_OF: ['member of', 'has the member'],
  MENTIONS: ['mentions', 'mentioned in'],
  OWNS: ['owns', 'owned by'],
  PART_OF: ['part of', 'includes'],
  PRODUCES: ['made', 'made by'],
  REFERENCES: ['uses', 'used by'],
  REPLIES_TO: ['replies to', 'answered by'],
  REQUIRES: ['needs', 'needed by'],
  SPAWNED_SUBAGENT: ['started', 'started by'],
  SUPERSEDES: ['replaces', 'replaced by'],
  SUPPORTS: ['backs up', 'backed up by'],
  TOUCHES: ['touches', 'touched by'],
  USES_PROCEDURE: ['followed', 'followed by'],
  VALIDATED_BY: ['checked against', 'used to check'],
};

/** The words before a connection's name, or null when there is nothing more to say. */
export function relationshipPhrase({
  relationship,
  direction,
}: Pick<RelatedEntitySummary, 'relationship' | 'direction'>): string | null {
  const type = relationship.toUpperCase();
  if (type === 'RELATED_TO') return null;
  const known = PHRASES[type];
  if (known) return known[direction === 'incoming' ? 1 : 0];
  // An unknown link only reads right in the direction it was named for.
  return direction === 'incoming' ? null : type.toLowerCase().replace(/_/g, ' ');
}
