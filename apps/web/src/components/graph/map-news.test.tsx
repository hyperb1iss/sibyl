import { act } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';
import { hiveFrom } from './hive/hive-data';
import { mapOf } from './hive/hive-fixtures';
import { MapNews } from './map-news';

const known = [{ name: 'plan', kind: 'task', project: 'Orders', person: 'Ada' }];
const before = hiveFrom(mapOf(known));
const after = hiveFrom(
  mapOf([
    ...known,
    { name: 'older', kind: 'task', person: 'Ada', day: 1 },
    { name: 'choice', kind: 'idea', project: 'Orders', person: 'Lin', day: 2 },
  ])
);

describe('MapNews', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });
  afterEach(() => vi.useRealTimers());

  it('says who saved the newest arrival, opens it, and steps aside', async () => {
    const onOpen = vi.fn();
    const { rerender, user } = render(<MapNews data={before} onOpen={onOpen} />);
    expect(screen.queryByRole('button')).toBeNull();

    rerender(<MapNews data={after} onOpen={onOpen} />);
    const news = screen.getByRole('button', { name: /Lin saved an idea in Orders/ });
    await user.click(news);
    expect(onOpen).toHaveBeenCalledWith('id:choice');

    act(() => vi.advanceTimersByTime(8000));
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('has nothing to say when something only went away', () => {
    const { rerender } = render(<MapNews data={after} onOpen={vi.fn()} />);
    rerender(<MapNews data={before} onOpen={vi.fn()} />);
    expect(screen.queryByRole('button')).toBeNull();
  });
});
