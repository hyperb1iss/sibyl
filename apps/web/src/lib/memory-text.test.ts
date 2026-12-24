import { describe, expect, it } from 'vitest';
import { descriptionRepeatsContent, memoryText } from './memory-text';

describe('descriptionRepeatsContent', () => {
  it('is true when both fields carry the same text', () => {
    expect(descriptionRepeatsContent('same body', 'same body ')).toBe(true);
  });

  it('is true when the description is a truncated preview of the content', () => {
    const content = 'Prod alert 2026-09-03 is the same class as 2026-06-17. Kong threshold 8.2KB.';
    for (const ending of ['', '...', '…']) {
      expect(
        descriptionRepeatsContent(`Prod alert 2026-09-03 is the same class${ending}`, content)
      ).toBe(true);
    }
  });

  it('is false when the description says something the content does not', () => {
    expect(descriptionRepeatsContent('A short summary', 'Full body with different words')).toBe(
      false
    );
  });

  it('is false when either side is empty', () => {
    expect(descriptionRepeatsContent('', 'body')).toBe(false);
    expect(descriptionRepeatsContent('desc', '')).toBe(false);
    expect(descriptionRepeatsContent(null, undefined)).toBe(false);
  });
});

describe('memoryText', () => {
  it('sets a short memory large, once', () => {
    const text = 'The nightly job stopped when its owner changed teams.';
    expect(memoryText({ description: text, content: text })).toEqual({ lead: text, body: null });
    expect(memoryText({ description: text, content: '' })).toEqual({ lead: text, body: null });
  });

  it('sends long or structured text to the reading surface', () => {
    const steps = 'Freeze the clock first.\n\n- then seed\n- then run';
    expect(memoryText({ description: 'Freeze the clock first...', content: steps })).toEqual({
      lead: null,
      body: steps,
    });
    const long = 'word '.repeat(200).trim();
    expect(memoryText({ description: long.slice(0, 200), content: long })).toEqual({
      lead: null,
      body: long,
    });
  });

  it('sends a plain paragraph there too, once it is more than a couple of lines', () => {
    const paragraph = `${'It only happens at the end of a day. '.repeat(6)}`.trim();
    expect(memoryText({ description: paragraph, content: paragraph })).toEqual({
      lead: null,
      body: paragraph,
    });
  });

  it('keeps a summary that says something the content does not', () => {
    expect(memoryText({ description: 'In short: backfill first.', content: '# Plan' })).toEqual({
      lead: 'In short: backfill first.',
      body: '# Plan',
    });
  });

  it('has nothing to show for an empty memory', () => {
    expect(memoryText({ description: '', content: null })).toEqual({ lead: null, body: null });
  });
});
