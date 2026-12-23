import { describe, expect, it } from 'vitest';
import type { TeamActivityPerson } from '@/lib/api/activity';
import type { MemoryAuditEvent } from '@/lib/api/memory';
import { render, screen } from '@/test/utils';
import { MemoryActivityFeed } from './memory-activity-feed';
import { buildTimeline } from './timeline';

const baseEvent: MemoryAuditEvent = {
  id: 'audit-dream',
  organization_id: 'org-1',
  user_id: 'user-1',
  action: 'memory.reflect.dream_promote',
  memory_scope: 'project',
  scope_key: 'project-a',
  project_id: 'project-a',
  source_surface: 'reflection_dream_cycle',
  source_ids: ['candidate-1', 'raw-1', 'raw-2', 'raw-3', 'raw-4', 'raw-5', 'raw-6', 'raw-1'],
  source_ids_truncated: 1,
  derived_ids: ['entity-1'],
  derived_ids_truncated: null,
  policy_allowed: true,
  policy_reason: 'auto_promote_candidate',
  details: { run_id: 'reflection_dream:org-1:run-1' },
  created_at: '2026-05-15T12:00:00Z',
};

const people = new Map([
  ['user-1', { user_id: 'user-1', name: 'Ada', avatar_url: null } as TeamActivityPerson],
]);

function feed(event: Partial<MemoryAuditEvent>) {
  return render(
    <MemoryActivityFeed
      entries={buildTimeline({ events: [{ ...baseEvent, ...event }], captures: [] })}
      people={people}
    />
  );
}

describe('MemoryActivityFeed', () => {
  it('keeps codes and IDs behind the details, with links to both ends', async () => {
    const { user } = feed({});

    expect(screen.getByRole('listitem')).toHaveTextContent(/Sibyl turned a note into a memory/);
    expect(screen.queryByText('auto promote candidate')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /details/i }));

    expect(screen.getByText('auto promote candidate')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'candidate-1' })).toHaveAttribute(
      'href',
      '/memory/sources/candidate-1'
    );
    expect(screen.getByRole('link', { name: 'entity-1' })).toHaveAttribute(
      'href',
      '/entities/entity-1'
    );
    // Seven different sources, six of them shown, and one the server left out.
    expect(screen.getByText('and 2 more')).toBeInTheDocument();
  });

  it('says why Sibyl held a note back', () => {
    feed({
      action: 'memory.reflect.dream_review',
      derived_ids: [],
      policy_allowed: false,
      policy_reason: 'duplicate_candidate',
    });

    expect(screen.getByRole('listitem')).toHaveTextContent(
      /Sibyl held back a note because it repeats another one/
    );
    expect(screen.queryByText('refused')).not.toBeInTheDocument();
  });

  it('names the person and the agent they sent', () => {
    feed({ action: 'memory.recall', details: { agent_id: 'agent:codex', result_count: 4 } });

    expect(screen.getByRole('listitem')).toHaveTextContent(
      /Ada's Codex looked something up and got four back/
    );
  });
});
