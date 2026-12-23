'use client';

import { type FormEvent, useState } from 'react';
import { toast } from 'sonner';
import {
  SettingsEmpty,
  SettingsField,
  SettingsForm,
  SettingsPageHeader,
  SettingsPageSkeleton,
  SettingsProblem,
  SettingsRow,
} from '@/components/settings/primitives';
import { Button } from '@/components/ui/button';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { Input } from '@/components/ui/input';
import type { OrgSummary } from '@/lib/api';
import { failureReason } from '@/lib/api/failure-reason';
import {
  useCreateOrg,
  useDeleteOrg,
  useMe,
  useOrgs,
  useSwitchOrg,
  useUpdateOrg,
} from '@/lib/hooks';

const ROLE_WORDS: Record<string, string> = {
  owner: 'you own it',
  admin: "you're an admin",
  member: "you're a member",
  viewer: 'you can read it',
};

const SLUG_HINT = 'What commands and links call it.';

function CreateOrgForm({ onDone }: { onDone: () => void }) {
  const [name, setName] = useState('');
  const [slug, setSlug] = useState('');
  const createOrg = useCreateOrg();

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim()) return;
    try {
      await createOrg.mutateAsync({ name: name.trim(), slug: slug.trim() || undefined });
      toast.success('Organization created');
      onDone();
    } catch (error) {
      toast.error(failureReason(error, "Couldn't create the organization."));
    }
  };

  return (
    <SettingsForm onSubmit={submit}>
      <div className="grid gap-5 sm:grid-cols-2">
        <SettingsField
          label="name"
          htmlFor="org-name"
          hint="A new organization starts with an empty memory of its own."
        >
          <Input
            id="org-name"
            value={name}
            onChange={event => setName(event.target.value)}
            placeholder="Acme"
            autoFocus
          />
        </SettingsField>
        <SettingsField
          label="short name"
          htmlFor="org-slug"
          hint={`${SLUG_HINT} Leave it empty to make one from the name.`}
        >
          <Input
            id="org-slug"
            value={slug}
            onChange={event => setSlug(event.target.value)}
            placeholder="acme"
          />
        </SettingsField>
      </div>
      <div className="flex flex-wrap gap-1">
        <Button type="submit" loading={createOrg.isPending} disabled={!name.trim()}>
          create organization
        </Button>
        <Button variant="ghost" onClick={onDone}>
          cancel
        </Button>
      </div>
    </SettingsForm>
  );
}

function EditOrgForm({ org, onDone }: { org: OrgSummary; onDone: () => void }) {
  const [name, setName] = useState(org.name);
  const [slug, setSlug] = useState(org.slug);
  const [confirming, setConfirming] = useState(false);
  const updateOrg = useUpdateOrg();
  const deleteOrg = useDeleteOrg();
  const canDelete = org.role === 'owner' && !org.is_personal;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    try {
      await updateOrg.mutateAsync({
        slug: org.slug,
        data: { name, slug: slug !== org.slug ? slug : undefined },
      });
      toast.success('Organization saved');
      onDone();
    } catch (error) {
      toast.error(failureReason(error, "Couldn't save the organization."));
    }
  };

  const remove = async () => {
    try {
      await deleteOrg.mutateAsync(org.slug);
      toast.success('Organization deleted');
    } catch (error) {
      toast.error(failureReason(error, "Couldn't delete the organization."));
    } finally {
      setConfirming(false);
    }
  };

  return (
    <SettingsForm onSubmit={submit}>
      <div className="grid gap-5 sm:grid-cols-2">
        <SettingsField label="name" htmlFor={`name-${org.id}`}>
          <Input
            id={`name-${org.id}`}
            value={name}
            onChange={event => setName(event.target.value)}
            autoFocus
          />
        </SettingsField>
        <SettingsField label="short name" htmlFor={`slug-${org.id}`} hint={SLUG_HINT}>
          <Input
            id={`slug-${org.id}`}
            value={slug}
            onChange={event => setSlug(event.target.value)}
          />
        </SettingsField>
      </div>
      <div className="flex flex-wrap justify-between gap-1">
        <div className="flex flex-wrap gap-1">
          <Button
            type="submit"
            loading={updateOrg.isPending}
            disabled={!name.trim() || !slug.trim()}
          >
            save
          </Button>
          <Button variant="ghost" onClick={onDone}>
            cancel
          </Button>
        </div>
        {canDelete && (
          <Button variant="danger" onClick={() => setConfirming(true)}>
            delete organization
          </Button>
        )}
      </div>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={`delete ${org.name}?`}
        description="Everything the organization remembers goes with it: memories, tasks, projects, sources and its list of backups, for everyone in it. You can't undo it."
        confirmLabel="delete organization"
        cancelLabel="cancel"
        loading={deleteOrg.isPending}
        onConfirm={remove}
      />
    </SettingsForm>
  );
}

function OrgRow({ org, isCurrent }: { org: OrgSummary; isCurrent: boolean }) {
  const [editing, setEditing] = useState(false);
  const switchOrg = useSwitchOrg();
  const canEdit = org.role === 'owner' || org.role === 'admin';

  if (editing) return <EditOrgForm org={org} onDone={() => setEditing(false)} />;

  const switchTo = async () => {
    try {
      await switchOrg.mutateAsync(org.slug);
      toast.success(`Switched to ${org.name}`);
    } catch {
      toast.error(`Couldn't switch to ${org.name}`);
    }
  };

  return (
    <SettingsRow
      label={org.name}
      hint={
        <>
          {isCurrent && (
            <>
              <span className="font-semibold text-sc-green">you're here now</span>,{' '}
            </>
          )}
          {org.is_personal ? 'your own space' : (ROLE_WORDS[org.role ?? ''] ?? ROLE_WORDS.member)}
        </>
      }
    >
      {!isCurrent && (
        <Button
          variant="secondary"
          onClick={switchTo}
          loading={switchOrg.isPending}
          aria-label={`switch to ${org.name}`}
        >
          switch
        </Button>
      )}
      {canEdit && (
        <Button
          variant="secondary"
          onClick={() => setEditing(true)}
          aria-label={`edit ${org.name}`}
        >
          edit
        </Button>
      )}
    </SettingsRow>
  );
}

export default function OrganizationsPage() {
  const [creating, setCreating] = useState(false);
  const { data, isLoading, error, refetch } = useOrgs();
  const { data: me } = useMe();

  if (isLoading) return <SettingsPageSkeleton rows={2} />;

  const currentId = me?.organization?.id;
  const orgs = [...(data?.orgs ?? [])].sort(
    (a, b) => Number(b.id === currentId) - Number(a.id === currentId)
  );
  const current = orgs.find(org => org.id === currentId);

  return (
    <>
      <SettingsPageHeader
        title={current ? `you're in ${current.name}.` : 'organizations'}
        actions={
          !creating && (
            <Button variant="secondary" onClick={() => setCreating(true)}>
              new organization
            </Button>
          )
        }
      />
      <div className="flex flex-col gap-1">
        {creating && <CreateOrgForm onDone={() => setCreating(false)} />}
        {error ? (
          <SettingsProblem
            action={
              <Button variant="secondary" onClick={() => refetch()}>
                try again
              </Button>
            }
          >
            Your organizations didn't load.
          </SettingsProblem>
        ) : orgs.length === 0 ? (
          <SettingsEmpty>
            You're not in an organization yet. Create one, or ask a teammate for an invite.
          </SettingsEmpty>
        ) : (
          orgs.map(org => <OrgRow key={org.id} org={org} isCurrent={org.id === currentId} />)
        )}
      </div>
    </>
  );
}
