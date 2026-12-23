'use client';

import { useSearchParams } from 'next/navigation';
import { type FormEvent, Suspense, useState } from 'react';
import { SibylLockup } from '@/components/brand/sibyl-logo';
import { Button } from '@/components/ui';
import { Spinner } from '@/components/ui/spinner';
import { api } from '@/lib/api';

const inputClasses =
  'w-full px-3 py-2.5 rounded-lg bg-sc-bg-highlight text-sc-fg-primary placeholder:text-sc-fg-subtle/50 transition-colors duration-200';

export default function ResetPasswordPage() {
  return (
    <Suspense fallback={<ResetPasswordSkeleton />}>
      <ResetPasswordContent />
    </Suspense>
  );
}

function ResetPasswordSkeleton() {
  return (
    <div className="min-h-dvh flex flex-col items-center justify-center px-4 py-12 bg-sc-bg-dark">
      <Spinner size="lg" color="purple" />
    </div>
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
    } catch {
      setError('Could not update that password. Request a new reset link.');
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <div className="min-h-dvh flex flex-col items-center justify-center px-4 py-12 bg-sc-bg-dark">
      <SibylLockup className="mb-10" />

      <div className="w-full max-w-sm animate-slide-up">
        <div className="bg-sc-bg-elevated rounded-xl overflow-hidden">
          <div className="border-b-4 border-sc-bg-dark py-3 text-center text-sm font-medium text-sc-fg-primary">
            Reset Password
          </div>

          <div className="p-6">
            {!token ? (
              <div className="space-y-5">
                <div className="text-sm px-3 py-2 rounded-lg bg-fill-red text-fill-ink">
                  Reset link is missing or expired.
                </div>
                <a
                  href="/login"
                  className="flex w-full items-center justify-center rounded-lg bg-fill-magenta px-4 py-2 text-sm font-medium text-fill-ink transition-all duration-200 hover:bg-fill-magenta-bright"
                >
                  Back to Sign In
                </a>
              </div>
            ) : isComplete ? (
              <div className="space-y-5">
                <div className="text-sm px-3 py-2 rounded-lg bg-fill-green text-fill-ink">
                  Password updated.
                </div>
                <a
                  href="/login?reset=complete"
                  className="flex w-full items-center justify-center rounded-lg bg-fill-magenta px-4 py-2 text-sm font-medium text-fill-ink transition-all duration-200 hover:bg-fill-magenta-bright"
                >
                  Sign In
                </a>
              </div>
            ) : (
              <form aria-label="Set new password" onSubmit={handleSubmit} className="space-y-4">
                {error && (
                  <div className="text-sm px-3 py-2 rounded-lg bg-fill-red text-fill-ink">
                    {error}
                  </div>
                )}

                <div className="space-y-1.5">
                  <label
                    className="block text-xs font-medium text-sc-fg-muted"
                    htmlFor="new_password"
                  >
                    New Password
                  </label>
                  <input
                    id="new_password"
                    name="new_password"
                    type="password"
                    autoComplete="new-password"
                    minLength={8}
                    maxLength={128}
                    required
                    value={password}
                    onChange={event => setPassword(event.target.value)}
                    className={inputClasses}
                    placeholder="At least 8 characters"
                  />
                </div>

                <div className="space-y-1.5">
                  <label
                    className="block text-xs font-medium text-sc-fg-muted"
                    htmlFor="confirm_password"
                  >
                    Confirm Password
                  </label>
                  <input
                    id="confirm_password"
                    name="confirm_password"
                    type="password"
                    autoComplete="new-password"
                    minLength={8}
                    maxLength={128}
                    required
                    value={confirmPassword}
                    onChange={event => setConfirmPassword(event.target.value)}
                    className={inputClasses}
                    placeholder="Repeat your password"
                  />
                </div>

                <Button type="submit" variant="primary" loading={isSubmitting} className="w-full">
                  Update Password
                </Button>
              </form>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
