import { describe, expect, it } from 'vitest';
import type { EpicSummary } from '@/lib/api/work-items';
import { render, screen } from '@/test/utils';
import { EpicList } from './epic-list';
import { epicItem } from './epic-state';

function show(metadata: EpicSummary['metadata']) {
  const epic = { id: 'e', type: 'epic', name: 'Better search', description: '', metadata };
  render(<EpicList items={[epicItem(epic as EpicSummary)]} projectNames={new Map()} />);
  return screen.getByRole('link');
}

describe('EpicList', () => {
  it('says an epic is planned once, and that it has no tasks yet', () => {
    expect(show({ status: 'planning' })).toHaveAccessibleName(
      /^planned\s*Better search\s*no tasks yet$/
    );
  });

  it('says a finished epic is done once', () => {
    expect(show({ total_tasks: 3, completed_tasks: 3 })).toHaveAccessibleName(
      /^Better search\s*all three done/
    );
  });
});
