import { describe, expect, it } from 'vitest';
import { render } from '@/test/utils';
import { useFollowPick } from './follow-pick';

function Pane({ pickedId }: { pickedId: string | null }) {
  return <div ref={useFollowPick(pickedId, 'row-')} />;
}

const page = (pickedId: string | null) => (
  <main className="pt-4">
    <Pane pickedId={pickedId} />
  </main>
);

describe('useFollowPick', () => {
  it('stops the browser from restoring the list position while something is picked', () => {
    const { container, rerender } = render(page(null));
    const main = container.querySelector('main');
    expect(main).toHaveClass('pt-4', { exact: true });

    rerender(page('a'));
    expect(main).toHaveClass('max-lg:[overflow-anchor:none]');
    rerender(page('b'));
    expect(main).toHaveClass('max-lg:[overflow-anchor:none]');

    rerender(page(null));
    expect(main).toHaveClass('pt-4', { exact: true });
  });
});
