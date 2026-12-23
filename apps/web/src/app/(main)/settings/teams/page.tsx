'use client';

import { useState } from 'react';
import { toast } from 'sonner';
import { countWord } from '@/components/home/home-format';
import { OrgPeople } from '@/components/settings/org-people';
import {
  SettingsEmpty,
  SettingsPageHeader,
  SettingsPageSkeleton,
  SettingsProblem,
  SettingsRow,
  SettingsSection,
} from '@/components/settings/primitives';
import { Button } from '@/components/ui/button';
import type { OrgSummary } from '@/lib/api';
import { useMe, useOrgMembers, useOrgs, useSwitchOrg } from '@/lib/hooks';

function OtherOrg({ org, currentUserId }: { org: OrgSummary; currentUserId: string }) {
  const [open, setOpen] = useState(false);
  const switchOrg = useSwitchOrg();

  const switchTo = async () => {
    try {
      await switchOrg.mutateAsync(org.slug);
      toast.success(`Switched to ${org.name}`);
    } catch {
      toast.error(`Couldn't switch to ${org.name}`);
    }
  };

  return (
    <>
      <SettingsRow label={org.name}>
        <Button
          variant="secondary"
          aria-expanded={open}
          aria-label={`people in ${org.name}`}
          onClick={() => setOpen(value => !value)}
        >
          {open ? 'hide people' : 'show people'}
        </Button>
        <Button
          variant="secondary"
          onClick={switchTo}
          loading={switchOrg.isPending}
          aria-label={`switch to ${org.name}`}
        >
          switch
        </Button>
      </SettingsRow>
      {open && (
        <div className="mb-6">
          <OrgPeople org={org} currentUserId={currentUserId} />
        </div>
      )}
    </>
  );
}

export default function TeamsPage() {
  const { data, isLoading, error, refetch } = useOrgs();
  const { data: me } = useMe();
  const orgs = data?.orgs ?? [];
  const current = orgs.find(org => org.id === me?.organization?.id);
  const others = orgs.filter(org => org !== current);
  const { data: people } = useOrgMembers(current?.slug ?? '');
  const userId = me?.user?.id ?? '';

  if (isLoading) return <SettingsPageSkeleton rows={3} />;

  if (error) {
    return (
      <>
        <SettingsPageHeader title="teams" />
        <SettingsProblem
          action={
            <Button variant="secondary" onClick={() => refetch()}>
              try again
            </Button>
          }
        >
          Your teams didn't load.
        </SettingsProblem>
      </>
    );
  }

  const count = people?.members.length;
  const title = !current
    ? 'teams'
    : count
      ? `${countWord(count)} ${count === 1 ? 'person' : 'people'} in ${current.name}.`
      : current.name;

  return (
    <>
      <SettingsPageHeader title={title} />
      {orgs.length === 0 && (
        <SettingsEmpty>
          You're not in an organization yet. Create one, or ask a teammate for an invite.
        </SettingsEmpty>
      )}
      {current && <OrgPeople org={current} currentUserId={userId} />}
      {others.length > 0 && (
        <SettingsSection title={current ? 'your other organizations' : 'your organizations'}>
          {others.map(org => (
            <OtherOrg key={org.id} org={org} currentUserId={userId} />
          ))}
        </SettingsSection>
      )}
    </>
  );
}
