'use client';

import { useState } from 'react';
import { toast } from 'sonner';
import { EmbeddingSettings } from '@/components/settings/embedding-settings';
import { JOBS, PROVIDER_NAMES } from '@/components/settings/llm-models';
import { LLMSurfaceRow } from '@/components/settings/llm-surface-row';
import {
  Disclosure,
  SettingsPageHeader,
  SettingsPageSkeleton,
  SettingsProblem,
} from '@/components/settings/primitives';
import {
  type KeyChecks,
  ProviderList,
  type ProviderState,
  type ProviderStatus,
  providerStatuses,
} from '@/components/settings/provider-list';
import { Button } from '@/components/ui/button';
import type { AIModelEntry, ApiKeyValidation } from '@/lib/api';
import { parseApiError } from '@/lib/api/errors';
import { useLLMRegistry, useLLMSettings, useSettings, useValidateApiKeys } from '@/lib/hooks';

// One array for every render, or each job would reset its draft.
const NO_ENTRIES: AIModelEntry[] = [];

function namesIn(statuses: ProviderStatus[], state: ProviderState): string[] {
  return statuses
    .filter(status => status.state === state)
    .map(status => PROVIDER_NAMES[status.provider]);
}

function listNames(names: string[]): string {
  return names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`;
}

function headline(statuses: ProviderStatus[]): string {
  const broken = namesIn(statuses, 'broken');
  if (broken.length > 0)
    return `${listNames(broken)} ${broken.length > 1 ? "aren't" : "isn't"} working.`;
  const missing = namesIn(statuses, 'missing');
  if (missing.length === 1) return `${missing[0]} needs a key.`;
  if (missing.length > 1) return `${listNames(missing)} need keys.`;
  return 'models are ready.';
}

function toChecks(result: ApiKeyValidation): KeyChecks {
  return {
    anthropic: { valid: result.anthropic_valid, error: result.anthropic_error },
    openai: { valid: result.openai_valid, error: result.openai_error },
    gemini: { valid: result.gemini_valid, error: result.gemini_error },
    // Null means nothing uses Bedrock, so nobody asked it.
    ...(typeof result.bedrock_valid === 'boolean' && {
      bedrock: { valid: result.bedrock_valid, error: result.bedrock_error ?? null },
    }),
  };
}

export default function AIModelsPage() {
  const settings = useSettings();
  const llm = useLLMSettings();
  const { data: registry } = useLLMRegistry('llm');
  const validation = useValidateApiKeys({ enabled: false });
  const [checks, setChecks] = useState<KeyChecks>({});
  const entries = registry?.entries ?? NO_ENTRIES;

  if (settings.isLoading || llm.isLoading) return <SettingsPageSkeleton rows={3} />;

  if (!settings.data || !llm.data) {
    const reason = parseApiError(settings.error ?? llm.error)?.message;
    return (
      <>
        <SettingsPageHeader title="AI models" />
        <SettingsProblem
          action={
            <Button
              variant="secondary"
              onClick={() => {
                settings.refetch();
                llm.refetch();
              }}
            >
              try again
            </Button>
          }
        >
          The model settings didn't load. {reason}
        </SettingsProblem>
      </>
    );
  }

  const settingsData = settings.data;
  const llmData = llm.data;
  const statuses = providerStatuses(settingsData, llmData, checks);
  const hasKeys = statuses.some(({ state }) => state === 'ready' || state === 'broken');

  const checkKeys = async () => {
    const { data, isError } = await validation.refetch();
    // A failed check still hands back what the last good one found.
    if (!data || isError) {
      toast.error("Couldn't check the keys");
      return;
    }
    const found = toChecks(data);
    setChecks(found);
    const after = providerStatuses(settingsData, llmData, found);
    if (after.some(({ state }) => state === 'broken')) toast.error(headline(after));
    else toast.success('Every key works');
  };

  return (
    <>
      <SettingsPageHeader
        title={headline(statuses)}
        lead="These settings cover every organization on this server."
        actions={
          hasKeys && (
            <Button variant="secondary" onClick={checkKeys} loading={validation.isFetching}>
              check keys
            </Button>
          )
        }
      />
      <ProviderList
        settings={settingsData}
        llm={llmData}
        entries={entries}
        checks={checks}
        onCheck={found => setChecks(current => ({ ...current, ...found }))}
      />
      <div className="mt-10 flex flex-col gap-1">
        <Disclosure label="choose a model for each job">
          {JOBS.map(job => (
            <LLMSurfaceRow
              key={job.id}
              job={job}
              surface={llmData.surfaces[job.id]}
              entries={entries}
            />
          ))}
        </Disclosure>
        <Disclosure label="search models">
          <EmbeddingSettings settings={settingsData} />
        </Disclosure>
      </div>
    </>
  );
}
