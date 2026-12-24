'use client';

import { useRouter } from 'next/navigation';
import { useEffect } from 'react';
import { EntryFrame } from '@/components/entry/entry-frame';
import { ENTRY_BUTTON, EntryHeading, EntrySkeleton } from '@/components/entry/entry-parts';
import { SetupWizard } from '@/components/setup';
import { isSetupAlreadyInitializedError } from '@/lib/api';
import { useSetupStatus } from '@/lib/hooks';

/**
 * Setup page - shown for fresh installs before any users exist.
 *
 * Checks setup status and either shows the wizard or goes home, which asks
 * anyone who isn't signed in to sign in. A server that people enter only
 * through a company provider has no wizard: the first sign-in sets it up.
 */
export default function SetupPage() {
  const router = useRouter();
  const { data: status, isLoading, error } = useSetupStatus({ validateKeys: true });

  useEffect(() => {
    if (status?.sso_first_run) {
      router.replace('/login');
    } else if ((status && !status.needs_setup) || isSetupAlreadyInitializedError(error)) {
      router.replace('/');
    }
  }, [status, error, router]);

  if (error && !isSetupAlreadyInitializedError(error)) {
    return (
      <EntryFrame lit={0}>
        <EntryHeading lead="Check that Sibyl's server is running, then try again.">
          the server isn't answering.
        </EntryHeading>
        <button
          type="button"
          onClick={() => window.location.reload()}
          className={`${ENTRY_BUTTON} max-w-md`}
        >
          try again
        </button>
      </EntryFrame>
    );
  }

  if (isLoading || !status?.needs_setup || status.sso_first_run) {
    return (
      <EntryFrame lit={0}>
        <EntrySkeleton label={isLoading ? 'Checking the server' : 'Opening Sibyl'} />
      </EntryFrame>
    );
  }

  return (
    <SetupWizard
      initialStatus={status}
      onComplete={() => {
        // Start with the signup cookies and discard pre-setup query caches.
        window.location.assign('/');
      }}
    />
  );
}
