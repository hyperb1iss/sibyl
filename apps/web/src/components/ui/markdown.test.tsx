import { describe, expect, it } from 'vitest';
import { render, screen } from '@/test/utils';
import { Markdown } from './markdown';

const oneLine = 'Run this:\n\n```bash\nsibyl health\n```\n\nThen use `sibyl context`.';

describe('Markdown', () => {
  it.each([false, true])(
    'keeps a one-line code block a block when restricted is %s',
    restricted => {
      render(<Markdown content={oneLine} restricted={restricted} />);

      expect(screen.getByText('sibyl health').closest('pre')).not.toBeNull();
      expect(screen.getByText('sibyl context').closest('pre')).toBeNull();
    }
  );
});
