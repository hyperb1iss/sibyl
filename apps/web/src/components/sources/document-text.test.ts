import { describe, expect, it } from 'vitest';
import { plain, withoutTitle } from './document-text';

describe('withoutTitle', () => {
  it('drops a first heading that repeats the title', () => {
    expect(withoutTitle('# Refund *API*\n\nHow refunds work.', 'Refund API')).toBe(
      'How refunds work.'
    );
  });

  it('keeps a first heading that says something else, and text without one', () => {
    expect(withoutTitle('# Overview\n\nText', 'Refund API')).toBe('# Overview\n\nText');
    expect(withoutTitle('Text\n\n# Refund API', 'Refund API')).toBe('Text\n\n# Refund API');
    expect(withoutTitle('## Refund API\n\nText', 'Refund API')).toBe('## Refund API\n\nText');
  });
});

describe('plain', () => {
  it('reads a heading the way it is shown', () => {
    expect(plain('## `create()` a [Refund](/refunds)')).toBe('create() a refund');
  });
});
