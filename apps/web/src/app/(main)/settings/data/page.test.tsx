import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';

const admin = vi.hoisted(() => ({ backup: vi.fn(), restore: vi.fn() }));

vi.mock('@/lib/api', () => ({ api: { admin } }));

import DataSettingsPage from './page';

const copy = {
  version: '3.0',
  entities: [],
  relationships: [],
  entity_count: 5,
  relationship_count: 0,
};

const result = {
  success: true,
  entities_restored: 0,
  relationships_restored: 0,
  entities_skipped: 5,
  relationships_skipped: 0,
  errors: [],
  duration_seconds: 1,
  integrity_conflicts: [],
};

async function restoreCopy() {
  const user = userEvent.setup();
  render(<DataSettingsPage />);
  await user.upload(
    screen.getByLabelText('Copy to restore'),
    new File([JSON.stringify(copy)], 'copy.json', { type: 'application/json' })
  );
  await user.click(await screen.findByRole('button', { name: 'restore' }));
}

describe('DataSettingsPage', () => {
  it('tells what was already here from what was deleted here since', async () => {
    admin.restore.mockResolvedValue({
      ...result,
      integrity_conflicts: [
        { source_id: 'a', reason: 'retained_tombstone' },
        { source_id: 'b', reason: 'retained_tombstone' },
        { source_id: 'c', reason: 'existing_source_preserved' },
      ],
    });
    await restoreCopy();

    expect(await screen.findByText(/3 were already here\./)).toBeInTheDocument();
    expect(
      screen.getByText(/2 stayed out, because they were deleted here since\./)
    ).toBeInTheDocument();
  });

  it('shows every reason why a restore did not finish', async () => {
    admin.restore.mockResolvedValue({
      ...result,
      success: false,
      errors: ['The graph closed.', 'Run the same restore again.'],
    });
    await restoreCopy();

    expect(await screen.findByRole('alert')).toHaveTextContent(
      "The restore didn't finish. The graph closed. Run the same restore again."
    );
  });
});
