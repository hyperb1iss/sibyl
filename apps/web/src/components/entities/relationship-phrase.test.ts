import { describe, expect, it } from 'vitest';
import { relationshipPhrase } from './relationship-phrase';

describe('relationshipPhrase', () => {
  it('reads from the page you are on, in both directions', () => {
    expect(relationshipPhrase({ relationship: 'SUPERSEDES', direction: 'outgoing' })).toBe(
      'replaces'
    );
    expect(relationshipPhrase({ relationship: 'SUPERSEDES', direction: 'incoming' })).toBe(
      'replaced by'
    );
    expect(relationshipPhrase({ relationship: 'depends_on', direction: 'incoming' })).toBe(
      'needed by'
    );
  });

  it('says nothing for a plain link', () => {
    expect(relationshipPhrase({ relationship: 'RELATED_TO', direction: 'outgoing' })).toBeNull();
  });

  it('only trusts an unknown link in the direction it was named for', () => {
    expect(relationshipPhrase({ relationship: 'INSPIRED_BY', direction: 'outgoing' })).toBe(
      'inspired by'
    );
    expect(relationshipPhrase({ relationship: 'INSPIRED_BY', direction: 'incoming' })).toBeNull();
  });
});
