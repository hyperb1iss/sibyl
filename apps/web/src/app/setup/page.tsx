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
 * Checks setup status and either shows the wizard or redirects to login.
 */
export default function SetupPage() {
  const router = useRouter();
  const { data: status, isLoading, error } = useSetupStatus({ validateKeys: true });

  // Redirect to login if setup is not needed
  useEffect(() => {
    if ((status && !status.needs_setup) || isSetupAlreadyInitializedError(error)) {
      router.replace('/login');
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

  if (isLoading || !status?.needs_setup) {
    return (
      <EntryFrame lit={0}>
        <EntrySkeleton label={isLoading ? 'Checking the server' : 'Opening sign-in'} />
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
