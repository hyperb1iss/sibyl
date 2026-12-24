import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';
import { StreamLane } from './stream-lane';
import { type Happening, LIVE, MINUTE, type Stream } from './streams';

const NOW = Date.parse('2026-12-24T12:00:00Z');

const happening = (id: string, at: number): Happening => ({
  id,
  at,
  verb: 'said',
  words: id,
  look: null,
  opens: null,
  page: null,
  doer: { id: 'ada', name: 'Ada', avatarUrl: null, agent: null },
});

const streamOf = (happenings: Happening[]): Stream => ({
  key: 'project:p1',
  name: 'Orders',
  about: null,
  happenings,
  earlier: 0,
  doers: [],
  talk: null,
});

const lane = (happenings: Happening[], now: number) => (
  <ul>
    <StreamLane
      stream={streamOf(happenings)}
      now={now}
      scale={LIVE}
      isSolo={false}
      picked={false}
      pickedId={null}
      onOpen={vi.fn()}
      onPick={vi.fn()}
    />
  </ul>
);

const mark = (id: string) => screen.getByRole('button', { name: `Ada said: ${id}` });

beforeEach(() => {
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(private readonly tell: (entries: unknown[]) => void) {}
      observe() {
        this.tell([{ contentRect: { width: 800 } }]);
      }
      disconnect = vi.fn();
    }
  );
});

describe('StreamLane', () => {
  it('lands what arrives and makes room for it at once, also when the list stays as long', () => {
    const first = [happening('one', NOW - 5 * MINUTE), happening('two', NOW - MINUTE)];
    const { rerender } = render(lane(first, NOW));
    expect(mark('two').querySelector('.stream-landing')).toBeNull();
    expect(mark('two').style.transitionDuration).toBe('');

    const later = NOW + 4000;
    rerender(lane([first[1], happening('three', later - 1000)], later));
    expect(mark('three').querySelector('.stream-landing')).not.toBeNull();
    expect(mark('two').querySelector('.stream-landing')).toBeNull();
    expect(mark('two').style.transitionDuration).toBe('400ms');

    rerender(lane([first[1], happening('three', later - 1000)], later + 4000));
    expect(mark('two').style.transitionDuration).toBe('');
  });
});
