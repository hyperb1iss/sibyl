'use client';

import { useRouter, useSearchParams } from 'next/navigation';
import { type FormEvent, Suspense, useEffect, useState } from 'react';
import { EntryFrame } from '@/components/entry/entry-frame';
import {
  ENTRY_BUTTON,
  ENTRY_BUTTON_QUIET,
  ENTRY_LINK,
  EntryField,
  EntryHeading,
  EntryNotice,
  EntrySkeleton,
  ServerNotAnswering,
} from '@/components/entry/entry-parts';
import { Textarea } from '@/components/ui/input';
import { type AuthProvider, api } from '@/lib/api';
import { useAuthProviders, useSetupStatus } from '@/lib/hooks';

type AuthMode = 'signin' | 'signup' | 'reset';

const ERROR_MESSAGES: Record<string, string> = {
  account_conflict: 'Could not create that account.',
  authentication_failed: 'Authentication failed. Please try again.',
  invalid_credentials: 'Invalid email or password.',
  invalid_invitation: 'Invitation is not valid for this account.',
  local_auth_disabled: 'Use your organization sign-in provider.',
  break_glass_expired: 'Break-glass access has ended.',
  break_glass_ip_denied: 'Break-glass access is not open to your address.',
  break_glass_reason_required: 'Enter an incident reason for break-glass access.',
  break_glass_reason_too_long: 'Break-glass access reason must be 512 characters or fewer.',
  signup_disabled: 'Account creation requires an invitation.',
  oidc_missing_role: 'Your account has no role in Sibyl yet. Ask whoever runs this server for one.',
};

/**
 * Validate redirect URL to prevent open redirect attacks.
 * Only allows relative URLs (starting with /).
 */
function getSafeRedirect(url: string | null): string | null {
  if (!url) return null;
  if (url.startsWith('/') && !url.startsWith('//')) {
    return url;
  }
  return null;
}

function getProviderHref(provider: AuthProvider, next: string | null): string {
  if (!next) {
    return provider.login_url;
  }
  const params = new URLSearchParams({ redirect: next });
  return `${provider.login_url}?${params.toString()}`;
}

export default function LoginPage() {
  return (
    <EntryFrame>
      <Suspense fallback={<EntrySkeleton />}>
        <LoginContent />
      </Suspense>
    </EntryFrame>
  );
}

function LoginContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const rawNext = searchParams.get('next');
  const error = searchParams.get('error');
  const inviteToken = searchParams.get('invite');
  const resetComplete = searchParams.get('reset') === 'complete';
  const next = getSafeRedirect(rawNext);

  const [mode, setMode] = useState<AuthMode>('signin');
  // Follows the person from one form to the next.
  const [email, setEmail] = useState('');

  // A fresh server makes its first account in the setup wizard, unless people
  // only sign in through a company provider. There, the first sign-in is the setup.
  const { data: setupStatus, isLoading: isCheckingSetup } = useSetupStatus();
  const opensSetup = Boolean(setupStatus?.needs_setup && !setupStatus.sso_first_run);
  const { data: authProviders, isLoading: isCheckingProviders } = useAuthProviders({
    enabled: !opensSetup,
  });

  useEffect(() => {
    if (opensSetup) {
      router.replace('/setup');
    }
  }, [opensSetup, router]);

  const oidcProviders = authProviders?.providers ?? [];
  const localAuthEnabled = authProviders?.local_auth_enabled ?? true;
  const breakGlassEnabled = authProviders?.break_glass_enabled ?? false;
  const allowSignup =
    localAuthEnabled && Boolean(setupStatus?.public_signups_enabled || inviteToken);
  // The code is whatever the address says, so "constructor" must not find one.
  const known = error !== null && Object.hasOwn(ERROR_MESSAGES, error);
  const errorMessage = known
    ? ERROR_MESSAGES[error]
    : error && 'Something went wrong. Please try again.';

  useEffect(() => {
    if (inviteToken) {
      setMode('signup');
    }
  }, [inviteToken]);

  useEffect(() => {
    if (!allowSignup && mode === 'signup') {
      setMode('signin');
    }
  }, [allowSignup, mode]);

  if (isCheckingSetup || isCheckingProviders || opensSetup) {
    return <EntrySkeleton label={opensSetup ? 'Opening setup' : 'Loading'} />;
  }

  // A guess here would show a password form to people who have no password.
  if (!authProviders) {
    return <ServerNotAnswering />;
  }

  if (mode === 'reset') {
    return (
      <PasswordResetRequestForm
        email={email}
        onEmailChange={setEmail}
        onBack={() => setMode('signin')}
      />
    );
  }

  if (!localAuthEnabled && oidcProviders.length === 0) {
    return (
      <EntryHeading lead="No way to sign in is turned on for this server. Whoever runs it can add one.">
        nobody can sign in yet.
      </EntryHeading>
    );
  }

  const signingUp = mode === 'signup';
  const heading = signingUp
    ? inviteToken
      ? "you're invited."
      : 'join your team.'
    : resetComplete
      ? 'password saved.'
      : 'sign in.';
  const lead = signingUp
    ? 'Make an account and you share one memory with everyone here.'
    : resetComplete
      ? 'Sign in with the new one.'
      : undefined;

  return (
    <>
      <EntryHeading lead={lead}>{heading}</EntryHeading>
      <div className="flex max-w-md flex-col gap-6">
        {errorMessage && <EntryNotice tone="bad">{errorMessage}</EntryNotice>}

        {oidcProviders.length > 0 && (
          <div className="flex flex-col gap-1">
            {oidcProviders.map(provider => (
              <a
                key={provider.name}
                href={getProviderHref(provider, next)}
                className={
                  localAuthEnabled || oidcProviders.length > 1 ? ENTRY_BUTTON_QUIET : ENTRY_BUTTON
                }
              >
                continue with {provider.label}
              </a>
            ))}
          </div>
        )}

        {localAuthEnabled && (
          <>
            {oidcProviders.length > 0 && (
              <p className="text-lg text-sc-fg-muted">or use your email.</p>
            )}
            {signingUp ? (
              <SignUpForm
                next={next}
                inviteToken={inviteToken}
                email={email}
                onEmailChange={setEmail}
              />
            ) : (
              <SignInForm
                next={next}
                inviteToken={inviteToken}
                breakGlassEnabled={breakGlassEnabled}
                email={email}
                onEmailChange={setEmail}
              />
            )}
            <div className="flex flex-wrap gap-x-8">
              {allowSignup && (
                <button
                  type="button"
                  className={ENTRY_LINK}
                  onClick={() => setMode(signingUp ? 'signin' : 'signup')}
                >
                  {signingUp ? 'I have an account' : 'create an account'}
                </button>
              )}
              {!signingUp && (
                <button type="button" className={ENTRY_LINK} onClick={() => setMode('reset')}>
                  forgot your password?
                </button>
              )}
            </div>
          </>
        )}
      </div>
    </>
  );
}

interface EmailProps {
  email: string;
  onEmailChange: (email: string) => void;
}

function SignInForm({
  next,
  inviteToken,
  breakGlassEnabled,
  email,
  onEmailChange,
}: EmailProps & {
  next: string | null;
  inviteToken: string | null;
  breakGlassEnabled: boolean;
}) {
  return (
    <form action="/api/auth/local/login" method="post" className="flex flex-col gap-6">
      <input type="hidden" name="redirect" value={next || '/'} />
      {inviteToken && <input type="hidden" name="invite_token" value={inviteToken} />}
      <EntryField
        id="email"
        name="email"
        label="email"
        type="email"
        autoComplete="email"
        required
        defaultValue={email}
        onChange={event => onEmailChange(event.target.value)}
      />
      <EntryField
        id="password"
        name="password"
        label="password"
        type="password"
        autoComplete="current-password"
        required
      />
      {breakGlassEnabled && (
        <div>
          <label
            htmlFor="break_glass_reason"
            className="mb-2 block text-lg font-semibold font-wide"
          >
            incident reason
          </label>
          <Textarea
            id="break_glass_reason"
            name="break_glass_reason"
            aria-describedby="break_glass_reason-hint"
            required
            maxLength={512}
            rows={3}
            className="px-5 text-lg"
          />
          <p id="break_glass_reason-hint" className="mt-2 text-sc-fg-muted">
            The incident or change record behind this emergency access.
          </p>
        </div>
      )}
      <button type="submit" className={ENTRY_BUTTON}>
        sign in
      </button>
    </form>
  );
}

function PasswordResetRequestForm({
  email,
  onEmailChange,
  onBack,
}: EmailProps & { onBack: () => void }) {
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setIsSubmitting(true);
    setMessage(null);
    setError(null);

    try {
      const response = await api.security.requestPasswordReset({ email });
      setMessage(response.message);
    } catch {
      setError('Could not send a reset email. Try again in a moment.');
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <>
      <EntryHeading focus lead="Tell us your email and we'll send you a link.">
        forgot it?
      </EntryHeading>
      <form
        aria-label="Reset password"
        onSubmit={handleSubmit}
        className="flex max-w-md flex-col gap-6"
      >
        {message && <EntryNotice tone="good">{message}</EntryNotice>}
        {error && <EntryNotice tone="bad">{error}</EntryNotice>}
        <EntryField
          id="reset_email"
          name="email"
          label="email"
          type="email"
          autoComplete="email"
          required
          value={email}
          onChange={event => onEmailChange(event.target.value)}
        />
        <button type="submit" disabled={isSubmitting} className={ENTRY_BUTTON}>
          {isSubmitting ? 'sending…' : 'send the link'}
        </button>
        <button type="button" className={`${ENTRY_LINK} self-start`} onClick={onBack}>
          back to sign-in
        </button>
      </form>
    </>
  );
}

function SignUpForm({
  next,
  inviteToken,
  email,
  onEmailChange,
}: EmailProps & { next: string | null; inviteToken: string | null }) {
  return (
    <form action="/api/auth/local/signup" method="post" className="flex flex-col gap-6">
      <input type="hidden" name="redirect" value={next || '/'} />
      {inviteToken && <input type="hidden" name="invite_token" value={inviteToken} />}
      <EntryField
        id="signup_name"
        name="name"
        label="your name"
        type="text"
        autoComplete="name"
        required
      />
      <EntryField
        id="signup_email"
        name="email"
        label="email"
        type="email"
        autoComplete="email"
        required
        defaultValue={email}
        onChange={event => onEmailChange(event.target.value)}
      />
      <EntryField
        id="signup_password"
        name="password"
        label="password"
        hint="At least 8 characters."
        type="password"
        autoComplete="new-password"
        minLength={8}
        required
      />
      <button type="submit" className={ENTRY_BUTTON}>
        create account
      </button>
    </form>
  );
}
