'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { toast } from 'sonner';
import { EditableText } from '@/components/editable';
import { PhotoDialog } from '@/components/settings/photo-dialog';
import {
  Disclosure,
  SettingsPageSkeleton,
  SettingsProblem,
  SettingsRow,
} from '@/components/settings/primitives';
import { PersonAvatar } from '@/components/team/person-avatar';
import { Button } from '@/components/ui/button';
import { api } from '@/lib/api';
import { queryKeys } from '@/lib/hooks';

export default function ProfilePage() {
  const queryClient = useQueryClient();
  const [photoOpen, setPhotoOpen] = useState(false);
  const {
    data: profile,
    isLoading,
    error,
    refetch,
  } = useQuery({ queryKey: ['user', 'profile'], queryFn: api.profile.get });

  const update = useMutation({
    mutationFn: api.profile.update,
    onSuccess: data => {
      queryClient.setQueryData(['user', 'profile'], data);
      // The sidebar shows the same name and photo.
      queryClient.invalidateQueries({ queryKey: queryKeys.auth.me });
      toast.success('Profile saved');
    },
    onError: () => {
      toast.error("Couldn't save your profile");
    },
  });

  if (isLoading) return <SettingsPageSkeleton rows={2} />;

  if (error || !profile) {
    return (
      <SettingsProblem
        action={
          <Button variant="secondary" onClick={() => refetch()}>
            try again
          </Button>
        }
      >
        Your profile didn't load.
      </SettingsProblem>
    );
  }

  const joined = new Date(profile.created_at).toLocaleDateString('en-US', {
    year: 'numeric',
    month: 'long',
    day: 'numeric',
  });

  return (
    <>
      <header className="mb-10 flex flex-wrap items-center gap-x-8 gap-y-5">
        <PersonAvatar
          name={profile.name || profile.email || ''}
          seed={profile.id}
          avatarUrl={profile.avatar_url}
          size="lg"
        />
        <div className="min-w-0 flex-[1_1_16rem]">
          <h1 className="text-display wrap-anywhere">
            <EditableText
              value={profile.name || ''}
              onSave={async name => {
                await update.mutateAsync({ name });
              }}
              placeholder="your name"
            />
          </h1>
          <p className="mt-3 text-xl text-sc-fg-muted wrap-anywhere">
            {profile.email ?? 'no email'}
          </p>
        </div>
      </header>

      <div className="flex flex-col gap-1">
        <SettingsRow
          label="photo"
          hint="Your team sees it next to everything you and your agents do."
        >
          <Button variant="secondary" onClick={() => setPhotoOpen(true)}>
            {profile.avatar_url ? 'change photo' : 'add a photo'}
          </Button>
        </SettingsRow>

        <Disclosure label="account details">
          <SettingsRow label="here since">
            <span className="text-lg">{joined}</span>
          </SettingsRow>
          <SettingsRow
            label="user ID"
            hint={<code className="text-sm break-all">{profile.id}</code>}
          >
            <Button
              variant="secondary"
              onClick={async () => {
                await navigator.clipboard.writeText(profile.id);
                toast.success('User ID copied');
              }}
            >
              copy
            </Button>
          </SettingsRow>
        </Disclosure>
      </div>

      <PhotoDialog
        open={photoOpen}
        onClose={() => setPhotoOpen(false)}
        currentUrl={profile.avatar_url}
        isSaving={update.isPending}
        onSave={async avatar_url => {
          await update.mutateAsync({ avatar_url });
          setPhotoOpen(false);
        }}
      />
    </>
  );
}
