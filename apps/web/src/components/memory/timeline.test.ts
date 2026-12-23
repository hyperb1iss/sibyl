import { describe, expect, it } from 'vitest';
import type {
  MemoryAuditEvent,
  MemorySourceInspectResponse,
  RawCaptureSummary,
} from '@/lib/api/memory';
import { activityHeadline, buildTimeline, foldRepeats, noteHistory } from './timeline';

const NOW = Date.parse('2026-05-15T12:00:00Z');

function event(changes: Partial<MemoryAuditEvent>): MemoryAuditEvent {
  return {
    id: 'event',
    organization_id: 'org-1',
    user_id: 'ada',
    action: 'memory.recall',
    memory_scope: 'project',
    scope_key: 'project-a',
    project_id: 'project-a',
    source_surface: 'mcp',
    source_ids: [],
    source_ids_truncated: null,
    derived_ids: [],
    derived_ids_truncated: null,
    policy_allowed: true,
    policy_reason: 'same_scope_read_allowed',
    details: {},
    created_at: '2026-05-15T11:00:00Z',
    ...changes,
  };
}

function note(changes: Partial<RawCaptureSummary>): RawCaptureSummary {
  return {
    id: 'raw-1',
    entity_id: null,
    title: 'Refunds take two days.',
    entity_type: 'raw_memory',
    tags: [],
    metadata: {},
    capture_surface: 'cli',
    review_state: 'pending',
    created_by_user_id: 'ada',
    created_at: '2026-05-15T10:00:00',
    ...changes,
  } as RawCaptureSummary;
}

function sentence(changes: Partial<MemoryAuditEvent>, captures: RawCaptureSummary[] = []): string {
  const entry = buildTimeline({ events: [event(changes)], captures }).find(
    ({ event: source }) => source !== null
  );
  return [entry?.before, entry?.subject?.words, entry?.after].filter(Boolean).join(' ');
}

describe('buildTimeline', () => {
  it('says what a recall found', () => {
    expect(sentence({ details: { result_count: 0 } })).toBe(
      'looked something up and found nothing'
    );
    expect(sentence({ details: { result_count: 3 } })).toBe(
      'looked something up and got three back'
    );
    expect(sentence({})).toBe('looked something up');
  });

  it('names the note it is about when it can', () => {
    const save = { action: 'memory.remember', derived_ids: ['raw-1'] };
    expect(sentence(save, [note({})])).toBe('saved Refunds take two days');
    expect(sentence(save)).toBe('saved a note');
  });

  it('marks refusals, except for what Sibyl holds back by itself', () => {
    const [refused] = buildTimeline({
      events: [event({ policy_allowed: false })],
      captures: [],
    });
    const [heldBack] = buildTimeline({
      events: [event({ action: 'memory.reflect.dream_review', policy_allowed: false })],
      captures: [],
    });
    expect(refused).toMatchObject({ tone: 'refused', automatic: false });
    expect(heldBack).toMatchObject({ tone: 'changed', automatic: true });
  });

  it('keeps a correction preview apart from the correction', () => {
    const tones = ['memory.correction.hide.preview', 'memory.correction.hide'].map(
      action => buildTimeline({ events: [event({ action })], captures: [] })[0].tone
    );
    expect(tones).toEqual(['read', 'changed']);
  });

  it('makes do with the words of an action it has never seen', () => {
    expect(sentence({ action: 'memory.space.member_added' })).toBe('space member added');
  });

  it('tells a saved note once, newest things first, reading bare times as UTC', () => {
    const entries = buildTimeline({
      events: [event({ id: 'save', action: 'memory.remember', derived_ids: ['raw-1'] })],
      captures: [
        note({}),
        note({ id: 'raw-2', title: 'Older', created_at: '2026-05-15T09:00:00' }),
        note({ id: 'raw-3', title: 'Newest', created_at: '2026-05-15T11:30:00' }),
        note({ id: 'raw-3', title: 'Newest', created_at: '2026-05-15T11:30:00' }),
      ],
    });
    expect(entries.map(({ id }) => id)).toEqual(['note-raw-3', 'save', 'note-raw-2']);
  });
});

describe('foldRepeats', () => {
  it('counts the same thing done in a row, and leaves out how each time ended', () => {
    const entries = buildTimeline({
      events: [
        event({ id: 'a', details: { result_count: 2 } }),
        event({ id: 'b', details: { result_count: 5 } }),
        event({ id: 'c', user_id: 'grace' }),
      ],
      captures: [],
    });
    const folded = foldRepeats(entries);
    expect(folded.map(({ times }) => times)).toEqual([2, 1]);
    expect(folded[0].after).toBe('');
  });
});

describe('activityHeadline', () => {
  it('leads with what came in, then reads, then quiet', () => {
    const saved = buildTimeline({ events: [], captures: [note({})] });
    const read = buildTimeline({ events: [event({})], captures: [] });
    const old = buildTimeline({
      events: [event({ created_at: '2026-05-01T00:00:00Z' })],
      captures: [],
    });
    expect(activityHeadline([...saved, ...read], NOW)).toBe('one thing came in since yesterday.');
    expect(activityHeadline(read, NOW)).toBe('one read since yesterday.');
    expect(activityHeadline(old, NOW)).toBe('quiet since yesterday.');
    expect(activityHeadline([], NOW)).toBe('nothing yet.');
  });
});

describe('noteHistory', () => {
  const source = {
    id: 'raw-1',
    organization_id: 'org-1',
    memory_scope: 'private',
    scope_key: null,
    project_id: null,
    recent_audit_events: [
      event({
        id: 'fix',
        action: 'memory.correction.mark_stale',
        source_ids: ['raw-1'],
        created_at: '2026-05-15T11:00:02Z',
      }),
    ],
    correction_history: [
      {
        action: 'mark_stale',
        reason: 'we ship daily now',
        created_at: '2026-05-15T11:00:00Z',
        created_by_user_id: 'ada',
      },
      { audit_event_id: 'fix', action: 'memory.correction.mark_stale' },
      { action: 'hide', reason: 'asked_to', created_at: '2026-04-01T00:00:00Z' },
    ],
  } as unknown as MemorySourceInspectResponse;

  it('tells each correction once, with the reason someone gave', () => {
    const entries = buildTimeline({ events: noteHistory(source), captures: [], here: 'raw-1' });
    expect(
      entries.map(({ before, subject, after }) =>
        [before, subject?.words, after].filter(Boolean).join(' ')
      )
    ).toEqual(['marked this note out of date because: we ship daily now', 'hid this note']);
  });
});
