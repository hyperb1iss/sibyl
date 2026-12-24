import { useMutation } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const me = vi.hoisted(() => ({ answer: {} as Record<string, unknown>, path: '/' }));
const realtime = vi.hoisted(() => vi.fn());

vi.mock('next/navigation', async original => ({
  ...(await original<typeof import('next/navigation')>()),
  usePathname: () => me.path,
}));
vi.mock('@/lib/hooks/auth', () => ({ useMe: () => me.answer }));
vi.mock('@/lib/hooks/realtime', () => ({ useRealtimeUpdates: realtime }));
vi.mock('@/lib/project-context', () => ({
  ProjectContextProvider: ({ children }: { children: React.ReactNode }) => children,
}));

import { Providers } from './providers';

const ada = { user: { id: 'ada' } };

describe('live updates', () => {
  beforeEach(() => {
    realtime.mockClear();
    me.path = '/';
  });

  it.each([
    ['somebody is signed in', { data: ada, isSuccess: true }, true],
    ['a later check failed', { data: ada, isSuccess: false, isError: true }, true],
    ['nobody has answered yet', { data: undefined, isSuccess: false }, undefined],
    ['nobody is signed in', { data: { user: null }, isSuccess: true }, false],
  ])('when %s', (_when, answer, expected) => {
    me.answer = answer;
    render(<Providers>page</Providers>);

    expect(realtime).toHaveBeenLastCalledWith(expected);
  });

  it('stay off on public pages', () => {
    me.path = '/login';
    me.answer = { data: ada, isSuccess: true };
    render(<Providers>page</Providers>);

    expect(realtime).toHaveBeenLastCalledWith(false);
  });
});

function Save({ answers }: { answers: unknown[] }) {
  const save = useMutation({ mutationFn: async (answer: unknown) => answer });
  return (
    <button
      type="button"
      onClick={() => {
        for (const answer of answers) save.mutate(answer);
      }}
    >
      save
    </button>
  );
}

describe('a change that was saved', () => {
  it('shows what the server wants whoever made it to know, and nothing else', async () => {
    const warning = "@grace can't open this task yet, so they get no message about it.";
    const quiet = [{ warnings: null }, { warnings: [] }, { id: 'task-1' }, undefined, []];
    const { container } = render(
      <Providers>
        <Save answers={[...quiet, { id: 'task-1', warnings: [warning] }]} />
      </Providers>
    );

    await userEvent.click(screen.getByRole('button', { name: 'save' }));

    expect(await screen.findByText(warning)).toBeInTheDocument();
    expect(container.querySelectorAll('[data-sonner-toast]')).toHaveLength(1);
  });
});
