import { describe, expect, it, vi } from 'vitest';
import type { SourceType } from '@/lib/api/sources';
import { render, screen } from '@/test/utils';
import { SourceRow } from './source-row';

function row(source_type: SourceType) {
  const onRead = vi.fn();
  const view = render(
    <SourceRow
      source={{
        id: 's1',
        type: 'source',
        name: 'Docs',
        description: '',
        metadata: { source_type, crawl_status: 'completed', document_count: 3 },
      }}
      started={false}
      progress={undefined}
      onRead={onRead}
      onStop={vi.fn()}
      onRecount={vi.fn()}
      onDelete={vi.fn()}
    />
  );
  return { ...view, onRead };
}

describe('SourceRow', () => {
  it('reads a folder again', async () => {
    const { user, onRead } = row('local');
    await user.click(screen.getByRole('button', { name: 'find new files: Docs' }));
    expect(onRead).toHaveBeenCalled();
  });

  it('opens and deletes a website, and does not offer to read it again', async () => {
    const { user } = row('website');
    expect(screen.getByRole('link', { name: 'Docs' })).toHaveAttribute('href', '/sources/s1');
    expect(screen.getAllByRole('button')).toEqual([
      screen.getByRole('button', { name: 'More for Docs' }),
    ]);

    await user.click(screen.getByRole('button', { name: 'More for Docs' }));
    await user.click(await screen.findByRole('menuitem', { name: 'delete' }));
    expect(
      await screen.findByText(/three pages it read there. It can't read them again/)
    ).toBeVisible();
  });
});
