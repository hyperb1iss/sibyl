'use client';

import { type FormEvent, useState } from 'react';
import { toast } from 'sonner';
import {
  SettingsProblem,
  SettingsRow,
  SettingsRowsSkeleton,
} from '@/components/settings/primitives';
import { PersonAvatar } from '@/components/team/person-avatar';
import { Button } from '@/components/ui/button';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { OrgMember, OrgSummary } from '@/lib/api';
import { failureReason } from '@/lib/api/failure-reason';
import {
  useCreateOrgInvitation,
  useDeleteOrgInvitation,
  useOrgInvitations,
  useOrgMembers,
  useRemoveOrgMember,
  useUpdateOrgMemberRole,
} from '@/lib/hooks';

const ROLES = ['owner', 'admin', 'member', 'viewer'] as const;
const NON_OWNER_ROLES = ['admin', 'member', 'viewer'] as const;
const INVITE_ROLES = ['member', 'admin', 'viewer'] as const;

/** The sign-in page that accepts an invitation, from the API's own accept link. */
export function inviteSignupUrl(acceptUrl: string | null): string {
  if (!acceptUrl) return '';
  const origin = typeof window === 'undefined' ? '' : window.location.origin;
  try {
    const url = new URL(acceptUrl, origin || undefined);
    const match = url.pathname.match(/\/invitations\/([^/]+)\/accept$/);
    if (!match) return acceptUrl;
    return `${origin || `${url.protocol}//${url.host}`}/login?invite=${encodeURIComponent(match[1])}`;
  } catch {
    return acceptUrl;
  }
}

async function copyInvite(url: string) {
  try {
    await navigator.clipboard.writeText(url);
    toast.success('Invite link copied');
  } catch {
    toast.error("Couldn't copy the link");
  }
}

function RoleSelect({
  label,
  value,
  roles,
  onChange,
  className = '',
}: {
  label: string;
  value: string;
  roles: readonly string[];
  onChange: (role: string) => void;
  className?: string;
}) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className={className} aria-label={label}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {roles.map(role => (
          <SelectItem key={role} value={role}>
            {role}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function Invites({ org }: { org: OrgSummary }) {
  const [email, setEmail] = useState('');
  const [role, setRole] = useState<string>('member');
  const [latest, setLatest] = useState<{ email: string; url: string } | null>(null);
  const { data } = useOrgInvitations(org.slug);
  const createInvitation = useCreateOrgInvitation();
  const deleteInvitation = useDeleteOrgInvitation();

  const invite = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const address = email.trim();
    if (!address) return;
    try {
      const result = await createInvitation.mutateAsync({ slug: org.slug, email: address, role });
      setLatest({ email: address, url: inviteSignupUrl(result.invitation.accept_url) });
      setEmail('');
    } catch (error) {
      toast.error(failureReason(error, "Couldn't create the invite."));
    }
  };

  const withdraw = async (invitationId: string) => {
    try {
      await deleteInvitation.mutateAsync({ slug: org.slug, invitationId });
      toast.success('Invite deleted');
    } catch (error) {
      toast.error(failureReason(error, "Couldn't delete the invite."));
    }
  };

  return (
    <>
      <form
        onSubmit={invite}
        className="grid gap-1 sm:grid-cols-[minmax(12rem,1fr)_180px_auto] [&_button]:min-h-14 [&_input]:min-h-14"
      >
        <Input
          type="email"
          value={email}
          onChange={event => setEmail(event.target.value)}
          placeholder="teammate@example.com"
          aria-label={`Invite email for ${org.name}`}
          className="text-lg"
        />
        <RoleSelect
          label="Invite role"
          value={role}
          roles={INVITE_ROLES}
          onChange={setRole}
          className="w-full"
        />
        <Button type="submit" loading={createInvitation.isPending} disabled={!email.trim()}>
          invite
        </Button>
      </form>

      {latest?.url && (
        <div className="flex flex-wrap items-center justify-between gap-x-8 gap-y-3 bg-fill-green px-5.5 py-5 text-fill-ink">
          <div className="min-w-0 flex-[1_1_16rem]">
            <p className="text-xl font-bold font-wide wrap-anywhere">
              send {latest.email} this link.
            </p>
            <input
              readOnly
              aria-label="Invite link"
              value={latest.url}
              onFocus={event => event.target.select()}
              className="mt-1 w-full bg-transparent font-mono text-sm outline-fill-ink"
            />
          </div>
          <button
            type="button"
            onClick={() => copyInvite(latest.url)}
            className="min-h-11 bg-fill-ink px-4.5 font-semibold font-wide text-fill-paper"
          >
            copy link
          </button>
        </div>
      )}

      {data?.invitations.map(invitation => {
        const url = inviteSignupUrl(invitation.accept_url);
        return (
          <SettingsRow
            key={invitation.id}
            label={invitation.email}
            hint={`invited as ${invitation.role}, hasn't joined yet`}
          >
            {url && (
              <Button
                variant="secondary"
                onClick={() => copyInvite(url)}
                aria-label={`copy the invite link for ${invitation.email}`}
              >
                copy link
              </Button>
            )}
            <Button
              variant="danger"
              onClick={() => withdraw(invitation.id)}
              aria-label={`delete the invite for ${invitation.email}`}
            >
              delete
            </Button>
          </SettingsRow>
        );
      })}
    </>
  );
}

const memberName = (member: OrgMember) => member.user.name || member.user.email || 'someone';

/** Everyone in an organization, their roles, and the invites on their way. */
export function OrgPeople({ org, currentUserId }: { org: OrgSummary; currentUserId: string }) {
  const [removing, setRemoving] = useState<OrgMember | null>(null);
  const { data, isLoading, error, refetch } = useOrgMembers(org.slug);
  const updateRole = useUpdateOrgMemberRole();
  const removeMember = useRemoveOrgMember();
  const isOwner = org.role === 'owner';
  const canManage = isOwner || org.role === 'admin';

  const changeRole = async (userId: string, role: string) => {
    try {
      await updateRole.mutateAsync({ slug: org.slug, userId, role });
      toast.success('Role changed');
    } catch {
      toast.error("Couldn't change the role");
    }
  };

  const remove = async () => {
    if (!removing) return;
    try {
      await removeMember.mutateAsync({ slug: org.slug, userId: removing.user.id });
      toast.success(`${memberName(removing)} removed`);
    } catch (cause) {
      toast.error(`Couldn't remove ${memberName(removing)}`, { description: failureReason(cause) });
    } finally {
      setRemoving(null);
    }
  };

  return (
    <div className="flex flex-col gap-1">
      {canManage && <Invites org={org} />}
      {isLoading && <SettingsRowsSkeleton rows={2} />}
      {error && (
        <SettingsProblem
          action={
            <Button variant="secondary" onClick={() => refetch()}>
              try again
            </Button>
          }
        >
          The people in {org.name} didn't load.
        </SettingsProblem>
      )}
      {data?.members.map(member => {
        const isYou = member.user.id === currentUserId;
        const name = memberName(member);
        const canChange = canManage && !isYou && (isOwner || member.role !== 'owner');
        return (
          <SettingsRow
            key={member.user.id}
            label={
              <span className="flex items-center gap-4">
                <PersonAvatar
                  name={name}
                  seed={member.user.id}
                  avatarUrl={member.user.avatar_url}
                  size="md"
                />
                <span className="min-w-0">
                  <span className="block">{isYou ? `${name} (you)` : name}</span>
                  {member.user.email && member.user.email !== name && (
                    <span className="block text-base font-normal font-stretch-normal text-sc-fg-muted">
                      {member.user.email}
                    </span>
                  )}
                </span>
              </span>
            }
          >
            {canChange ? (
              <>
                <RoleSelect
                  label={`Role for ${name}`}
                  value={member.role}
                  roles={isOwner ? ROLES : NON_OWNER_ROLES}
                  onChange={role => changeRole(member.user.id, role)}
                  className="w-36! min-w-0!"
                />
                <Button
                  variant="danger"
                  onClick={() => setRemoving(member)}
                  aria-label={`remove ${name}`}
                >
                  remove
                </Button>
              </>
            ) : (
              <span className="text-lg">{member.role}</span>
            )}
          </SettingsRow>
        );
      })}
      <ConfirmDialog
        open={!!removing}
        onOpenChange={open => !open && setRemoving(null)}
        title={`remove ${removing ? memberName(removing) : 'them'}?`}
        description={`They and their agents lose access to ${org.name}. What they saved stays.`}
        confirmLabel="remove"
        cancelLabel="cancel"
        loading={removeMember.isPending}
        onConfirm={remove}
      />
    </div>
  );
}
