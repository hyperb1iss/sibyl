import { expect, it, vi } from 'vitest';
import type { OrgSummary } from '@/lib/api';
import { render, screen } from '@/test/utils';
import { OrgPeople } from './org-people';

const removeMember = vi.hoisted(() => vi.fn());
const toast = vi.hoisted(() => ({ error: vi.fn(), success: vi.fn() }));

vi.mock('sonner', () => ({ toast }));
vi.mock('@/lib/hooks', () => {
  const idle = () => ({ isPending: false, mutateAsync: vi.fn() });
  return {
    useCreateOrgInvitation: idle,
    useDeleteOrgInvitation: idle,
    useUpdateOrgMemberRole: idle,
    useRemoveOrgMember: () => ({ isPending: false, mutateAsync: removeMember }),
    useOrgInvitations: () => ({ data: { invitations: [] }, isLoading: false }),
    useOrgMembers: () => ({
      data: {
        members: [{ role: 'owner', user: { id: 'grace', name: 'Grace', email: 'g@example.test' } }],
      },
      isLoading: false,
    }),
  };
});

const org = { id: 'org-1', slug: 'acme', name: 'Acme', role: 'owner' } as OrgSummary;

it('says in words why a person was not removed', async () => {
  removeMember.mockRejectedValue(
    new Error(
      JSON.stringify({
        error: 'conflict',
        message: 'Acme needs at least one owner',
        request_id: 'r',
      })
    )
  );
  const { user } = render(<OrgPeople org={org} currentUserId="ada" />);

  await user.click(screen.getByRole('button', { name: 'remove Grace' }));
  await user.click(await screen.findByRole('button', { name: 'remove' }));

  expect(toast.error).toHaveBeenCalledWith("Couldn't remove Grace", {
    description: 'Acme needs at least one owner.',
  });
});
