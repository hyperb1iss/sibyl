'use client';

import { type FormEvent, useState } from 'react';
import { toast } from 'sonner';
import { RelativeTime } from '@/components/net/net-primitives';
import { deviceName } from '@/components/settings/device-name';
import {
  SettingsEmpty,
  SettingsField,
  SettingsForm,
  SettingsPageHeader,
  SettingsProblem,
  SettingsRow,
  SettingsRowsSkeleton,
  SettingsSection,
} from '@/components/settings/primitives';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { Input } from '@/components/ui/input';
import type { ApiKey } from '@/lib/api';
import { failureReason } from '@/lib/api/failure-reason';
import {
  useApiKeys,
  useChangePassword,
  useCreateApiKey,
  useRevokeAllSessions,
  useRevokeApiKey,
  useRevokeSession,
  useSessions,
} from '@/lib/hooks';

const MIN_PASSWORD = 8;
const SESSIONS_SHOWN = 5;

function LoadProblem({ what, retry }: { what: string; retry: () => void }) {
  return (
    <SettingsProblem
      action={
        <Button variant="secondary" onClick={retry}>
          try again
        </Button>
      }
    >
      {what} didn't load.
    </SettingsProblem>
  );
}

function PasswordForm({ onDone }: { onDone: () => void }) {
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [repeat, setRepeat] = useState('');
  const [visible, setVisible] = useState(false);
  const changePassword = useChangePassword();
  const type = visible ? 'text' : 'password';

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (next !== repeat) {
      toast.error("The new passwords don't match");
      return;
    }
    if (next.length < MIN_PASSWORD) {
      toast.error(`Use at least ${MIN_PASSWORD} characters`);
      return;
    }
    try {
      await changePassword.mutateAsync({ current_password: current, new_password: next });
      toast.success('Password changed. You are signed out everywhere else.');
      onDone();
    } catch (error) {
      toast.error(failureReason(error, "Couldn't change your password."));
    }
  };

  return (
    <SettingsForm onSubmit={submit}>
      <SettingsField label="current password" htmlFor="current-password">
        <Input
          id="current-password"
          type={type}
          autoComplete="current-password"
          value={current}
          onChange={event => setCurrent(event.target.value)}
          autoFocus
        />
      </SettingsField>
      <div className="grid gap-5 sm:grid-cols-2">
        <SettingsField
          label="new password"
          htmlFor="new-password"
          hint={`At least ${MIN_PASSWORD} characters.`}
        >
          <Input
            id="new-password"
            type={type}
            autoComplete="new-password"
            value={next}
            onChange={event => setNext(event.target.value)}
          />
        </SettingsField>
        <SettingsField label="new password again" htmlFor="confirm-password">
          <Input
            id="confirm-password"
            type={type}
            autoComplete="new-password"
            value={repeat}
            onChange={event => setRepeat(event.target.value)}
          />
        </SettingsField>
      </div>
      <Checkbox
        checked={visible}
        onCheckedChange={checked => setVisible(checked === true)}
        label="show passwords"
      />
      <div className="flex flex-wrap gap-1">
        <Button
          type="submit"
          loading={changePassword.isPending}
          disabled={!current || !next || !repeat}
        >
          change password
        </Button>
        <Button variant="ghost" onClick={onDone}>
          cancel
        </Button>
      </div>
    </SettingsForm>
  );
}

function Password() {
  const [editing, setEditing] = useState(false);
  if (editing) return <PasswordForm onDone={() => setEditing(false)} />;
  return (
    <SettingsRow label="password">
      <Button variant="secondary" onClick={() => setEditing(true)}>
        change password
      </Button>
    </SettingsRow>
  );
}

function Sessions() {
  const { data, isLoading, error, refetch } = useSessions();
  const revoke = useRevokeSession();
  const revokeAll = useRevokeAllSessions();
  const [confirming, setConfirming] = useState(false);
  const [showAll, setShowAll] = useState(false);

  const sessions = [...(data?.sessions ?? [])].sort(
    (a, b) => Number(b.is_current) - Number(a.is_current)
  );
  const shown = showAll ? sessions : sessions.slice(0, SESSIONS_SHOWN);

  const signOut = async (id: string) => {
    try {
      await revoke.mutateAsync(id);
      toast.success('Signed out');
    } catch {
      toast.error("Couldn't sign that one out");
    }
  };

  const signOutOthers = async () => {
    try {
      await revokeAll.mutateAsync();
      toast.success('Signed out everywhere else');
    } catch {
      toast.error("Couldn't sign out everywhere else");
    } finally {
      setConfirming(false);
    }
  };

  return (
    <SettingsSection
      title="where you're signed in"
      actions={
        sessions.length > 1 && (
          <Button variant="danger" onClick={() => setConfirming(true)}>
            sign out everywhere else
          </Button>
        )
      }
    >
      {isLoading && <SettingsRowsSkeleton rows={2} />}
      {error && <LoadProblem what="Your sign-ins" retry={() => refetch()} />}
      {shown.map(session => (
        <SettingsRow
          key={session.id}
          label={
            <span title={session.user_agent ?? undefined}>{deviceName(session.user_agent)}</span>
          }
          hint={
            <>
              {session.is_current ? (
                <span className="font-semibold text-sc-green">you're here now</span>
              ) : (
                <>
                  last used <RelativeTime iso={session.last_used_at ?? session.created_at} />
                </>
              )}
              {session.ip_address && `, from ${session.ip_address}`}
            </>
          }
        >
          {!session.is_current && (
            <Button
              variant="danger"
              onClick={() => signOut(session.id)}
              aria-label={`sign out ${deviceName(session.user_agent)}`}
            >
              sign out
            </Button>
          )}
        </SettingsRow>
      ))}
      {sessions.length > shown.length && (
        <button
          type="button"
          onClick={() => setShowAll(true)}
          className="min-h-14 bg-sc-bg-elevated px-5.5 text-left text-lg font-semibold -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
        >
          show all {sessions.length.toLocaleString('en-US')}
        </button>
      )}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="sign out everywhere else?"
        description="You stay signed in here. Every other browser and program using your account has to sign in again."
        confirmLabel="sign out everywhere else"
        cancelLabel="cancel"
        loading={revokeAll.isPending}
        onConfirm={signOutOthers}
      />
    </SettingsSection>
  );
}

const SOON_MS = 7 * 24 * 60 * 60 * 1000;

function shortDate(iso: string): string {
  return new Date(iso).toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  });
}

function KeyExpiry({ expiresAt }: { expiresAt: string }) {
  const left = new Date(expiresAt).getTime() - Date.now();
  if (left <= 0) {
    return (
      <span className="font-semibold text-sc-red">stopped working {shortDate(expiresAt)}</span>
    );
  }
  return (
    <span className={left <= SOON_MS ? 'font-semibold text-sc-yellow' : ''}>
      works until {shortDate(expiresAt)}
    </span>
  );
}

function KeyRow({ apiKey, onRevoke }: { apiKey: ApiKey; onRevoke: () => void }) {
  return (
    <SettingsRow
      label={apiKey.name}
      hint={
        <>
          {apiKey.last_used_at ? (
            <>
              last used <RelativeTime iso={apiKey.last_used_at} />
            </>
          ) : (
            'never used'
          )}
          {apiKey.expires_at && (
            <>
              , <KeyExpiry expiresAt={apiKey.expires_at} />
            </>
          )}
          {apiKey.prefix && (
            <>
              , starts with <code className="text-[0.9em]">{apiKey.prefix}</code>
            </>
          )}
        </>
      }
    >
      <Button variant="danger" onClick={onRevoke} aria-label={`revoke ${apiKey.name}`}>
        revoke
      </Button>
    </SettingsRow>
  );
}

function NewKey({ value, onDone }: { value: string; onDone: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="bg-fill-green px-5.5 py-6 text-fill-ink">
      <p className="text-2xl font-bold font-wide">copy this key now.</p>
      <p className="mt-1 text-lg font-medium">It's shown once. Anyone who has it can act as you.</p>
      <code className="mt-4 block text-lg font-medium break-all">{value}</code>
      <div className="mt-5 flex flex-wrap gap-1">
        <button
          type="button"
          onClick={async () => {
            await navigator.clipboard.writeText(value);
            setCopied(true);
            toast.success('Key copied');
          }}
          className="min-h-11 bg-fill-ink px-4.5 font-semibold font-wide text-fill-paper"
        >
          {copied ? 'copied' : 'copy key'}
        </button>
        <button
          type="button"
          onClick={onDone}
          className="min-h-11 px-4.5 font-semibold font-wide underline underline-offset-4"
        >
          I've saved it
        </button>
      </div>
    </div>
  );
}

function ApiKeys() {
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState('');
  const [newKey, setNewKey] = useState<string | null>(null);
  const [revoking, setRevoking] = useState<ApiKey | null>(null);
  const { data, isLoading, error, refetch } = useApiKeys();
  const createKey = useCreateApiKey();
  const revokeKey = useRevokeApiKey();

  const create = async (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim()) return;
    try {
      const result = await createKey.mutateAsync({ name: name.trim() });
      setNewKey(result.key);
      setName('');
      setCreating(false);
    } catch (cause) {
      toast.error(failureReason(cause, "Couldn't create the key."));
    }
  };

  const revoke = async () => {
    if (!revoking) return;
    try {
      await revokeKey.mutateAsync(revoking.id);
      toast.success('Key revoked');
    } catch {
      toast.error("Couldn't revoke the key");
    } finally {
      setRevoking(null);
    }
  };

  return (
    <SettingsSection
      title="API keys"
      lead="For scripts and agents that sign in as you."
      actions={
        !creating &&
        !newKey && (
          <Button variant="secondary" onClick={() => setCreating(true)}>
            new key
          </Button>
        )
      }
    >
      {newKey && <NewKey value={newKey} onDone={() => setNewKey(null)} />}
      {creating && (
        <SettingsForm onSubmit={create}>
          <SettingsField label="what's it for?" htmlFor="api-key-name">
            <Input
              id="api-key-name"
              value={name}
              onChange={event => setName(event.target.value)}
              placeholder="nightly backup script"
              autoFocus
            />
          </SettingsField>
          <div className="flex flex-wrap gap-1">
            <Button type="submit" loading={createKey.isPending} disabled={!name.trim()}>
              create key
            </Button>
            <Button variant="ghost" onClick={() => setCreating(false)}>
              cancel
            </Button>
          </div>
        </SettingsForm>
      )}
      {isLoading && <SettingsRowsSkeleton rows={1} />}
      {error && <LoadProblem what="Your keys" retry={() => refetch()} />}
      {data?.api_keys.length === 0 && !creating && !newKey && (
        <SettingsEmpty>No keys yet.</SettingsEmpty>
      )}
      {data?.api_keys.map(key => (
        <KeyRow key={key.id} apiKey={key} onRevoke={() => setRevoking(key)} />
      ))}
      <ConfirmDialog
        open={!!revoking}
        onOpenChange={open => !open && setRevoking(null)}
        title={`revoke “${revoking?.name ?? ''}”?`}
        description="Anything using this key stops working right away. You can't undo it."
        confirmLabel="revoke key"
        cancelLabel="cancel"
        loading={revokeKey.isPending}
        onConfirm={revoke}
      />
    </SettingsSection>
  );
}

export default function SecurityPage() {
  return (
    <>
      <SettingsPageHeader title="security" />
      <Password />
      <Sessions />
      <ApiKeys />
    </>
  );
}
