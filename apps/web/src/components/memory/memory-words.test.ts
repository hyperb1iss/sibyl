import { describe, expect, it } from 'vitest';
import { captureKind, textAfterTitle, utcTime } from './memory-words';

describe('textAfterTitle', () => {
  it('drops a title the text opens with', () => {
    expect(textAfterTitle('Ship in two phases.', 'Ship in two phases.\n\nRecorded by Ada.')).toBe(
      'Recorded by Ada.'
    );
    expect(textAfterTitle('Ship in two phases.', 'Ship in two phases.')).toBeNull();
  });

  it('keeps every word when the title only starts the sentence', () => {
    const text = 'Ship in two phases because the lock is long.';
    expect(textAfterTitle('Ship in two', text)).toBe(text);
    expect(textAfterTitle('A name someone gave it', text)).toBe(text);
  });

  it('has nothing to add for an empty note', () => {
    expect(textAfterTitle('Untitled', '  ')).toBeNull();
  });
});

describe('utcTime', () => {
  it('marks a time without a zone as UTC and leaves the rest alone', () => {
    expect(utcTime('2026-12-23T07:06:10.053222')).toBe('2026-12-23T07:06:10.053222Z');
    expect(utcTime('2026-12-23T07:06:10Z')).toBe('2026-12-23T07:06:10Z');
    expect(utcTime('2026-12-23T07:06:10+02:00')).toBe('2026-12-23T07:06:10+02:00');
  });
});

describe('captureKind', () => {
  it('uses the kind the author gave a private note', () => {
    expect(
      captureKind({ entity_type: 'raw_memory', metadata: { remember_kind: 'decision' } })
    ).toBe('decision');
    expect(captureKind({ entity_type: 'pattern', metadata: { remember_kind: 'decision' } })).toBe(
      'pattern'
    );
    expect(captureKind({ entity_type: 'raw_memory', metadata: {} })).toBe('raw_memory');
  });
});
