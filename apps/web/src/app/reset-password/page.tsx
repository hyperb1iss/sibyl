'use client';

import { useSearchParams } from 'next/navigation';
import { type FormEvent, Suspense, useState } from 'react';
import { EntryFrame } from '@/components/entry/entry-frame';
import {
  ENTRY_BUTTON,
  EntryField,
  EntryHeading,
  EntryNotice,
  EntrySkeleton,
} from '@/components/entry/entry-parts';
import { api } from '@/lib/api';
import { parseApiError } from '@/lib/api/errors';
import { failureReason } from '@/lib/api/failure-reason';

export default function ResetPasswordPage() {
  return (
    <EntryFrame>
      <Suspense fallback={<EntrySkeleton />}>
        <ResetPasswordContent />
      </Suspense>
    </EntryFrame>
  );
}

function ResetPasswordContent() {
  const searchParams = useSearchParams();
  const token = searchParams.get('token') ?? '';
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isComplete, setIsComplete] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);

    if (password !== confirmPassword) {
      setError('Passwords do not match.');
      return;
    }

    setIsSubmitting(true);
    try {
      await api.security.confirmPasswordReset({ token, new_password: password });
      setIsComplete(true);
    } catch (cause) {
      // Only a refused link needs a new one. After anything else this one still works.
      setError(
        parseApiError(cause)?.error === 'invalid_request'
          ? 'Could not update that password. Request a new reset link.'
          : failureReason(cause, 'Could not update that password. Try again.')
      );
    } finally {
      setIsSubmitting(false);
    }
  }

  if (!token) {
    return (
      <>
        <EntryHeading lead="It's missing its code or has expired. Ask for a new one from the sign-in page.">
          that link is no good.
        </EntryHeading>
        <a href="/login" className={`${ENTRY_BUTTON} max-w-md`}>
          back to sign-in
        </a>
      </>
    );
  }

  if (isComplete) {
    return (
      <>
        <EntryHeading focus>password saved.</EntryHeading>
        <a href="/login?reset=complete" className={`${ENTRY_BUTTON} max-w-md`}>
          sign in
        </a>
      </>
    );
  }

  return (
    <>
      <EntryHeading>new password.</EntryHeading>
      <form
        aria-label="Set new password"
        onSubmit={handleSubmit}
        className="flex max-w-md flex-col gap-6"
      >
        {error && <EntryNotice tone="bad">{error}</EntryNotice>}
        <EntryField
          id="new_password"
          name="new_password"
          label="new password"
          hint="At least 8 characters."
          type="password"
          autoComplete="new-password"
          minLength={8}
          maxLength={128}
          required
          value={password}
          onChange={event => setPassword(event.target.value)}
        />
        <EntryField
          id="confirm_password"
          name="confirm_password"
          label="once more"
          type="password"
          autoComplete="new-password"
          minLength={8}
          maxLength={128}
          required
          value={confirmPassword}
          onChange={event => setConfirmPassword(event.target.value)}
        />
        <button type="submit" disabled={isSubmitting} className={ENTRY_BUTTON}>
          {isSubmitting ? 'saving…' : 'save password'}
        </button>
      </form>
    </>
  );
}
