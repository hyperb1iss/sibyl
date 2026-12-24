import { describe, expect, it } from 'vitest';
import type { TaskSummary } from '@/lib/api/work-items';
import { render, screen } from '@/test/utils';
import { TaskGroups } from './task-rows';

const task = (name: string, status: string) =>
  ({ id: name, type: 'task', name, description: '', metadata: { status } }) as TaskSummary;

describe('TaskGroups', () => {
  it('calls an archived task archived, not backlog', () => {
    render(<TaskGroups tasks={[task('Old portal', 'archived')]} withDone />);

    expect(screen.getByRole('img', { name: 'archived' })).toBeInTheDocument();
    expect(screen.queryByRole('img', { name: 'backlog' })).not.toBeInTheDocument();
  });

  it('reads a name once, and shows all of it on hover', () => {
    render(<TaskGroups tasks={[task('Ship it', 'doing')]} />);

    const row = screen.getByRole('link', { name: /^doing\s*Ship it$/ });
    expect(row).toHaveAccessibleDescription('');
    expect(screen.getByTitle('Ship it')).toHaveTextContent(/^Ship it$/);
  });
});
