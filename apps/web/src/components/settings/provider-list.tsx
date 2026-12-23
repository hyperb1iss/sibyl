'use client';

import { type ReactNode, useState } from 'react';
import { toast } from 'sonner';
import {
  describeUse,
  JOBS,
  PROVIDER_NAMES,
  type ProviderUse,
  providerUse,
  switchPlan,
} from '@/components/settings/llm-models';
import { ServerOwnedNote } from '@/components/settings/primitives';
import { ProviderKeyDialog } from '@/components/settings/provider-key-dialog';
import { Button } from '@/components/ui/button';
import type {
  AIModelEntry,
  LLMProviderName,
  LLMSettingsResponse,
  SettingInfo,
  SettingsResponse,
} from '@/lib/api';
import { useDeleteSetting, useUpdateLLMSurface, useUpdateSettings } from '@/lib/hooks';

type KeyedProvider = Exclude<LLMProviderName, 'bedrock'>;

const KEYS: Record<KeyedProvider, { setting: `${KeyedProvider}_api_key`; placeholder: string }> = {
  anthropic: { setting: 'anthropic_api_key', placeholder: 'sk-ant-…' },
  openai: { setting: 'openai_api_key', placeholder: 'sk-…' },
  gemini: { setting: 'gemini_api_key', placeholder: 'AIza…' },
};

/** What a check found, for the providers that have been checked. */
export type KeyChecks = Partial<Record<LLMProviderName, { valid: boolean; error: string | null }>>;

export type ProviderState = 'ready' | 'missing' | 'broken' | 'unused';

export interface ProviderStatus {
  provider: LLMProviderName;
  state: ProviderState;
  use: ProviderUse;
}

/** How each provider stands. Bedrock signs in with AWS, so it is listed only where it is used. */
export function providerStatuses(
  settings: SettingsResponse,
  llm: LLMSettingsResponse,
  checks: KeyChecks
): ProviderStatus[] {
  return (['anthropic', 'openai', 'gemini', 'bedrock'] as const).flatMap(provider => {
    const use = providerUse(provider, llm, settings);
    const used = use.jobs.length > 0 || use.search;
    if (provider === 'bedrock' && !used) return [];
    const signedIn =
      provider === 'bedrock' || Boolean(settings.settings[KEYS[provider].setting]?.configured);
    let state: ProviderState = used ? 'missing' : 'unused';
    if (signedIn) state = checks[provider]?.valid === false ? 'broken' : 'ready';
    return [{ provider, state, use }];
  });
}

const STATES: Record<ProviderState, { word: string; fill: string }> = {
  ready: { word: 'ready', fill: 'bg-fill-green text-fill-ink' },
  missing: { word: 'needs a key', fill: 'bg-fill-yellow text-fill-ink' },
  broken: { word: 'not working', fill: 'bg-fill-red text-fill-ink' },
  unused: { word: 'no key', fill: 'bg-fill-slate text-fill-paper' },
};

function ProviderRow({
  status: { provider, state, use },
  setting,
  error,
  children,
}: {
  status: ProviderStatus;
  setting: SettingInfo | undefined;
  error?: string | null;
  children: ReactNode;
}) {
  return (
    <li className="flex flex-col bg-sc-bg-elevated sm:flex-row">
      <span
        className={`shrink-0 px-4.5 py-1.5 text-lg font-bold font-wide sm:w-42 sm:py-5 ${STATES[state].fill}`}
      >
        {STATES[state].word}
      </span>
      <div className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-x-8 gap-y-3 px-5.5 py-4">
        <div className="min-w-0 flex-[1_1_14rem]">
          <h3 className="text-xl font-semibold font-wide">{PROVIDER_NAMES[provider]}</h3>
          <p className="text-sc-fg-muted wrap-anywhere">
            {describeUse(use)}
            {setting?.masked && <> Its key is {setting.masked}.</>}
            {provider === 'bedrock' && ' Signs in with the AWS credentials on the server.'}
            {setting?.locked_by_env && setting.env_var && (
              <>
                {' '}
                <ServerOwnedNote envVar={setting.env_var} />
              </>
            )}
          </p>
          {state === 'broken' && error && (
            <p className="font-semibold text-sc-red wrap-anywhere">{error}</p>
          )}
        </div>
        <div className="flex flex-wrap gap-1">{children}</div>
      </div>
    </li>
  );
}

/** Every provider Sibyl can use: whether it works, what it does here, and its key. */
export function ProviderList({
  settings,
  llm,
  entries,
  checks,
  onCheck,
}: {
  settings: SettingsResponse;
  llm: LLMSettingsResponse;
  entries: AIModelEntry[];
  checks: KeyChecks;
  onCheck: (checks: KeyChecks) => void;
}) {
  const [editing, setEditing] = useState<KeyedProvider | null>(null);
  const updateSettings = useUpdateSettings();
  const deleteSetting = useDeleteSetting();
  const updateSurface = useUpdateLLMSurface();

  const saveKey = async (provider: KeyedProvider, value: string): Promise<string | null> => {
    const { setting } = KEYS[provider];
    try {
      const result = (await updateSettings.mutateAsync({ [setting]: value })).validation[setting];
      if (!result?.valid)
        return result?.error || `${PROVIDER_NAMES[provider]} turned the key down.`;
    } catch {
      return "The key couldn't be saved. Try again.";
    }
    onCheck({ [provider]: { valid: true, error: null } });
    setEditing(null);
    toast.success(`${PROVIDER_NAMES[provider]} is ready`);
    return null;
  };

  const removeKey = async (provider: KeyedProvider) => {
    try {
      await deleteSetting.mutateAsync(KEYS[provider].setting);
      onCheck({ [provider]: undefined });
      toast.success('Key removed');
    } catch {
      toast.error("Couldn't remove the key");
    }
  };

  const switchAll = async (provider: LLMProviderName) => {
    try {
      for (const step of switchPlan(llm, provider, entries)) await updateSurface.mutateAsync(step);
      toast.success(`${PROVIDER_NAMES[provider]} runs your models now`);
    } catch {
      toast.error("Couldn't switch every job over");
    }
  };

  return (
    <>
      <ul className="flex flex-col gap-1">
        {providerStatuses(settings, llm, checks).map(status => {
          const { provider } = status;
          const key = provider === 'bedrock' ? null : KEYS[provider];
          const setting = key ? settings.settings[key.setting] : undefined;
          const name = PROVIDER_NAMES[provider];
          const canSwitch =
            status.state === 'ready' && switchPlan(llm, provider, entries).length > 0;
          return (
            <ProviderRow
              key={provider}
              status={status}
              setting={setting}
              error={checks[provider]?.error}
            >
              {canSwitch && (
                <Button
                  variant="secondary"
                  onClick={() => switchAll(provider)}
                  loading={updateSurface.isPending}
                  aria-label={
                    status.use.jobs.length > 0 && status.use.jobs.length < JOBS.length
                      ? `use ${name} for the other jobs too`
                      : `use ${name} for every job`
                  }
                >
                  use for every job
                </Button>
              )}
              {provider !== 'bedrock' && !setting?.locked_by_env && (
                <Button
                  variant={status.state === 'missing' ? 'primary' : 'secondary'}
                  onClick={() => setEditing(provider)}
                  aria-label={
                    setting?.configured ? `replace the ${name} key` : `add the ${name} key`
                  }
                >
                  {setting?.configured ? 'replace key' : 'add key'}
                </Button>
              )}
              {provider !== 'bedrock' &&
                setting?.source === 'database' &&
                setting.configured &&
                !setting.locked_by_env && (
                  <Button
                    variant="danger"
                    onClick={() => removeKey(provider)}
                    loading={deleteSetting.isPending}
                    aria-label={`remove the ${name} key`}
                  >
                    remove
                  </Button>
                )}
            </ProviderRow>
          );
        })}
      </ul>
      {editing && (
        <ProviderKeyDialog
          name={PROVIDER_NAMES[editing]}
          placeholder={KEYS[editing].placeholder}
          replacing={Boolean(settings.settings[KEYS[editing].setting]?.configured)}
          onSave={value => saveKey(editing, value)}
          onClose={() => setEditing(null)}
        />
      )}
    </>
  );
}
