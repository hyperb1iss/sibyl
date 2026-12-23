import { describe, expect, it, vi } from 'vitest';
import type { TeamActivityPerson } from '@/lib/api/activity';
import { render, screen } from '@/test/utils';
import { PersonCard, QuietPerson } from './person-card';
import { fixtureMessages } from './team-activity.fixtures';
import type { RoomPerson } from './team-format';

const PERSON: TeamActivityPerson = {
  user_id: 'user_grace',
  name: 'Grace Hopper',
  email: null,
  avatar_url: null,
  role: 'member',
  kind: 'user',
  sponsor_user_id: null,
  counts: {
    captures: 1,
    tasks_created: 0,
    tasks_completed: 0,
    decisions: 0,
    notes: 0,
    procedures: 0,
    other: 0,
  },
  last_active_at: '2026-11-05T10:00:00Z',
};

const ENTRY: RoomPerson = {
  person: PERSON,
  agents: [],
  listening: false,
  lastPostAt: null,
  said: null,
  around: true,
};

describe('PersonCard', () => {
  it("links the member's inbox to their messages, above the card-wide filter button", async () => {
    const onToggle = vi.fn();
    const { user } = render(
      <PersonCard entry={ENTRY} selected={false} isYou={false} onToggle={onToggle} inbox="@grace" />
    );

    const link = screen.getByRole('link', { name: '@grace' });
    expect(link).toHaveAttribute('href', '/net?channel=%40grace');
    expect(link.className).toContain('z-10');
    await user.click(screen.getByRole('button', { name: 'Grace Hopper' }));
    expect(onToggle).toHaveBeenCalledWith('user_grace');
  });

  it('shows no handle until the directory has one', () => {
    render(<PersonCard entry={ENTRY} selected={false} isYou={false} onToggle={vi.fn()} />);
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('names the agents, says who is listening, and opens what was last said', () => {
    const said = fixtureMessages(Date.now()).messages[1];
    render(
      <PersonCard
        entry={{
          ...ENTRY,
          listening: true,
          agents: [
            { name: 'Codex', listening: true, lastPostAt: said.created_at },
            { name: 'her\u202emes', listening: false, lastPostAt: null },
          ],
          said,
        }}
        selected={false}
        isYou
        onToggle={vi.fn()}
      />
    );

    const [codex, spoofed] = screen.getAllByRole('listitem');
    expect(codex).toHaveTextContent('with Codex, listening now');
    // Agents name themselves, so a hidden character in one is drawn as a mark.
    expect(spoofed).toHaveTextContent('with herRLOmes');
    const link = screen.getByRole('link', { name: /The race is fixed/ });
    expect(link).toHaveAttribute('href', '/net?channel=%23reviews&thread=gh%3Aacme%2Fapp%2342');
    expect(link.className).toContain('z-10');
  });
});

describe('QuietPerson', () => {
  it('links to their messages beside the filter button', async () => {
    const onToggle = vi.fn();
    const { user } = render(
      <QuietPerson
        entry={{ ...ENTRY, around: false }}
        selected={false}
        isYou={false}
        onToggle={onToggle}
        inbox="@grace"
      />
    );

    const link = screen.getByRole('link', { name: '@grace' });
    expect(link).toHaveAttribute('href', '/net?channel=%40grace');
    expect(link.closest('button')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Grace Hopper' }));
    expect(onToggle).toHaveBeenCalledWith('user_grace');
  });
});
