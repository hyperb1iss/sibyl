'use client';

import { type FormEvent, useState } from 'react';
import {
  ENTRY_BUTTON,
  ENTRY_LINK,
  EntryField,
  EntryHeading,
  EntryNotice,
} from '@/components/entry/entry-parts';
import { failureReason } from '@/lib/api/failure-reason';

interface AdminAccountStepProps {
  onBack: () => void;
  onAccountCreated: () => void;
}

export function AdminAccountStep({ onBack, onAccountCreated }: AdminAccountStepProps) {
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setIsSubmitting(true);
    setError(null);

    const formData = new FormData(e.currentTarget);
    const name = formData.get('name') as string;
    const email = formData.get('email') as string;
    const password = formData.get('password') as string;
    const confirmPassword = formData.get('confirmPassword') as string;

    // Client-side validation
    if (password !== confirmPassword) {
      setError("Those two passwords don't match.");
      setIsSubmitting(false);
      return;
    }

    if (password.length < 8) {
      setError('The password needs at least 8 characters.');
      setIsSubmitting(false);
      return;
    }

    try {
      // Use fetch directly to hit the signup endpoint
      const response = await fetch('/api/auth/local/signup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, email, password }),
        credentials: 'include', // Include cookies
      });

      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.detail || `Signup failed: ${response.status}`);
      }

      // Account created successfully - tokens are now in cookies
      onAccountCreated();
    } catch (err) {
      setError(failureReason(err, "That didn't work. Try again."));
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <>
      <EntryHeading
        focus
        lead="The first account runs the server. You can invite everyone else later."
      >
        now, you.
      </EntryHeading>
      <form onSubmit={handleSubmit} className="flex flex-col gap-6">
        {error && <EntryNotice tone="bad">{error}</EntryNotice>}
        <div className="grid gap-6 sm:grid-cols-2">
          <EntryField
            id="name"
            name="name"
            label="your name"
            type="text"
            required
            autoComplete="name"
          />
          <EntryField
            id="email"
            name="email"
            label="email"
            type="email"
            required
            autoComplete="email"
          />
          <EntryField
            id="password"
            name="password"
            label="password"
            hint="At least 8 characters."
            type="password"
            required
            autoComplete="new-password"
            minLength={8}
          />
          <EntryField
            id="confirmPassword"
            name="confirmPassword"
            label="once more"
            type="password"
            required
            autoComplete="new-password"
            minLength={8}
          />
        </div>
        <button type="submit" disabled={isSubmitting} className={ENTRY_BUTTON}>
          {isSubmitting ? 'making it…' : 'make my account'}
        </button>
        <button
          type="button"
          onClick={onBack}
          disabled={isSubmitting}
          className={`${ENTRY_LINK} self-start`}
        >
          back
        </button>
      </form>
    </>
  );
}
