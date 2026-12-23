import { describe, expect, it } from 'vitest';
import { usageSentence } from './usage';

describe('usageSentence', () => {
  it('counts recalls, help and harm in words', () => {
    expect(usageSentence({ retrieval_count: 1, citation_count: 0, misled_count: 0 })).toBe(
      'recalled once'
    );
    expect(usageSentence({ retrieval_count: 40, citation_count: 2, misled_count: 1 })).toBe(
      'recalled 40 times, helped twice, led someone wrong once'
    );
  });

  it('separates "not yet" from "not known"', () => {
    expect(usageSentence({ retrieval_count: 0 })).toBe('not recalled yet');
    expect(usageSentence({ language: 'python' })).toBeNull();
  });

  it('never says a memory that helped was not recalled', () => {
    expect(usageSentence({ retrieval_count: 0, citation_count: 1 })).toBe('helped once');
  });
});
