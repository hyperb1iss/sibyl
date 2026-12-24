'use client';

import { useState } from 'react';
import { toast } from 'sonner';
import { DidMarks } from '@/components/team/did-marks';
import { PersonAvatar } from '@/components/team/person-avatar';
import { didParts } from '@/components/team/team-format';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { Trash } from '@/components/ui/icons';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { failureReason } from '@/lib/api/failure-reason';
import type { ProjectDefaultMemoryScope, ProjectMember, ProjectRole } from '@/lib/api/work-items';
import {
  useMe,
  useProjectMembers,
  useProjectSettings,
  useRemoveProjectMember,
  useUpdateProjectMemberRole,
  useUpdateProjectSettings,
} from '@/lib/hooks';
import { useTeamActivity } from '@/lib/hooks/activity';

const ROLES: Record<ProjectRole, string> = {
  project_owner: 'owner',
  project_maintainer: 'maintainer',
  project_contributor: 'contributor',
  project_viewer: 'viewer',
};
const GRANTABLE = (Object.keys(ROLES) as ProjectRole[]).filter(role => role !== 'project_owner');

const SHARING: Record<ProjectDefaultMemoryScope, { label: string; meaning: string }> = {
  private: {
    label: 'private',
    meaning: 'What each person saves here stays theirs until they share it.',
  },
  project: {
    label: 'shared with the project',
    meaning: 'What people save here is there for everyone in the project.',
  },
};

function personName({ user }: ProjectMember): string {
  return user.name || user.email || 'someone';
}

/** Who works on the project and what they did in it this month. */
function People({ projectId }: { projectId: string }) {
  const { data: me } = useMe();
  const { data } = useProjectMembers(projectId);
  const { data: activity } = useTeamActivity({ window: '30d', projectId });
  const updateRole = useUpdateProjectMemberRole();
  const removeMember = useRemoveProjectMember();
  const [leaving, setLeaving] = useState<ProjectMember | null>(null);

  if (!data?.members.length) return null;

  const counts = new Map(activity?.people.map(person => [person.user_id, person.counts]));

  const changeRole = async (userId: string, role: ProjectRole) => {
    try {
      await updateRole.mutateAsync({ projectId, userId, role });
      toast.success(`Now a ${ROLES[role]}`);
    } catch {
      toast.error("That role didn't change. Try again.");
    }
  };

  const remove = async () => {
    if (!leaving) return;
    try {
      await removeMember.mutateAsync({ projectId, userId: leaving.user.id });
      toast.success('Removed');
      setLeaving(null);
    } catch (error) {
      toast.error(failureReason(error, "They weren't removed. Try again."));
    }
  };

  return (
    <>
      <ul className="flex flex-col gap-1">
        {data.members.map(member => {
          const { user, role, is_owner } = member;
          const name = personName(member);
          const mine = user.id === me?.user?.id;
          const theirs = counts.get(user.id);
          const did = theirs ? didParts(theirs) : [];
          return (
            <li
              key={user.id}
              className="flex flex-wrap items-center gap-x-5 gap-y-3 bg-sc-bg-elevated px-5 py-4"
            >
              <PersonAvatar name={name} seed={user.id} avatarUrl={user.avatar_url} size="md" />
              <div className="min-w-0 flex-[1_1_12rem]">
                <p className="text-xl leading-tight font-semibold font-wide break-words">
                  {name}
                  {mine && ', you'}
                </p>
                {did.length > 0 ? (
                  <DidMarks
                    parts={did}
                    label={`What ${name} did this month`}
                    className="mt-1 text-sc-fg-muted"
                  />
                ) : (
                  <p className="text-sc-fg-muted">Quiet in this project this month.</p>
                )}
              </div>
              {data.can_manage && !is_owner && !mine ? (
                <div className="flex gap-1">
                  <Select
                    value={role}
                    onValueChange={value => void changeRole(user.id, value as ProjectRole)}
                  >
                    <SelectTrigger aria-label={`Role for ${name}`}>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {GRANTABLE.map(option => (
                        <SelectItem key={option} value={option}>
                          {ROLES[option]}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <button
                    type="button"
                    onClick={() => setLeaving(member)}
                    aria-label={`Remove ${name}`}
                    className="flex size-11 shrink-0 items-center justify-center bg-sc-bg-highlight text-sc-fg-muted transition-colors duration-100 hover:bg-fill-red hover:text-fill-ink"
                  >
                    <Trash width={18} height={18} aria-hidden="true" />
                  </button>
                </div>
              ) : (
                <span className="font-semibold">{ROLES[role]}</span>
              )}
            </li>
          );
        })}
      </ul>
      <ConfirmDialog
        open={leaving !== null}
        onOpenChange={open => !open && setLeaving(null)}
        title={`Remove ${leaving ? personName(leaving) : 'them'}?`}
        description="They can't open this project or its tasks any more."
        confirmLabel="Remove"
        loading={removeMember.isPending}
        onConfirm={() => void remove()}
      />
    </>
  );
}

function MemorySharing({ projectId }: { projectId: string }) {
  const { data, isLoading, isError } = useProjectSettings(projectId);
  const update = useUpdateProjectSettings();

  if (isLoading || isError || !data) return null;

  const { label, meaning } = SHARING[data.default_memory_scope];

  const change = async (scope: ProjectDefaultMemoryScope) => {
    try {
      await update.mutateAsync({ projectId, defaultMemoryScope: scope });
      toast.success(`New memories are ${SHARING[scope].label}`);
    } catch {
      toast.error("That didn't change. Try again.");
    }
  };

  return (
    <div className="flex flex-wrap items-center gap-x-8 gap-y-3 bg-sc-bg-elevated px-5 py-4">
      <div className="min-w-0 flex-[1_1_16rem]">
        <h3 className="text-xl font-semibold font-wide">new memories</h3>
        <p className="text-sc-fg-muted">{meaning}</p>
      </div>
      {data.can_manage ? (
        <Select
          value={data.default_memory_scope}
          onValueChange={value => void change(value as ProjectDefaultMemoryScope)}
          disabled={update.isPending}
        >
          <SelectTrigger aria-label="Who sees new memories" className="w-auto!">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {(Object.keys(SHARING) as ProjectDefaultMemoryScope[]).map(scope => (
              <SelectItem key={scope} value={scope}>
                {SHARING[scope].label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : (
        <span className="font-semibold">{label}</span>
      )}
    </div>
  );
}

export function ProjectPeople({ projectId }: { projectId: string }) {
  return (
    <div className="flex flex-col gap-1">
      <People projectId={projectId} />
      <MemorySharing projectId={projectId} />
    </div>
  );
}
