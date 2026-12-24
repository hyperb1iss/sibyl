'use client';

import { type FormEvent, useEffect, useMemo, useState } from 'react';
import { toast } from 'sonner';
import {
  isCuratedModel,
  type Job,
  modelsForProvider,
  PROVIDER_NAMES,
  PROVIDERS,
  providerOf,
  recommendedModel,
} from '@/components/settings/llm-models';
import { ServerOwnedNote, SettingsField, SettingsProblem } from '@/components/settings/primitives';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type {
  AIModelEntry,
  LLMConfigValueField,
  LLMProviderName,
  LLMSurfaceSettings,
  LLMTestResult,
  UpdateLLMSurfaceRequest,
} from '@/lib/api/admin';
import { parseLockedByEnv } from '@/lib/api/errors';
import { failureReason } from '@/lib/api/failure-reason';
import { useTestLLMSurface, useUpdateLLMSurface } from '@/lib/hooks/admin';

const CUSTOM_MODEL = '__custom__';

interface SurfaceDraft {
  provider: LLMProviderName;
  model: string;
  customModel: string;
  temperature: string;
  maxTokens: string;
  timeoutSeconds: string;
  customConfirmed: boolean;
}

function fieldText(value: string | number | null) {
  return value === null || value === undefined ? '' : String(value);
}

function createDraft(surface: LLMSurfaceSettings, entries: AIModelEntry[]): SurfaceDraft {
  const provider = providerOf(surface.provider.value);
  const model = fieldText(surface.model.value);
  const custom = model ? !isCuratedModel(entries, provider, model) : false;
  return {
    provider,
    model,
    customModel: custom ? model : '',
    temperature: fieldText(surface.temperature.value),
    maxTokens: fieldText(surface.max_tokens.value),
    timeoutSeconds: fieldText(surface.timeout_seconds.value),
    customConfirmed: false,
  };
}

/** A field that was emptied is null, which removes what was saved for it. */
function numberToSave(text: string, field: LLMConfigValueField): number | null | undefined {
  const entered = text.trim();
  if (entered) return Number(entered);
  return field.value === null ? undefined : null;
}

/** What to save. A field the server's environment sets is refused, so it is left out. */
function buildRequest(draft: SurfaceDraft, surface: LLMSurfaceSettings): UpdateLLMSurfaceRequest {
  const custom = draft.customModel.trim();
  const request: UpdateLLMSurfaceRequest = {};
  if (!surface.provider.locked_by_env) request.provider = draft.provider;
  if (!surface.model.locked_by_env) {
    request.model = draft.model === CUSTOM_MODEL || custom ? custom : draft.model.trim();
  }
  if (!surface.temperature.locked_by_env) {
    request.temperature = numberToSave(draft.temperature, surface.temperature);
  }
  if (!surface.timeout_seconds.locked_by_env) {
    request.timeout_seconds = numberToSave(draft.timeoutSeconds, surface.timeout_seconds);
  }
  if (!surface.max_tokens.locked_by_env) {
    request.max_tokens = numberToSave(draft.maxTokens, surface.max_tokens);
  }
  return request;
}

function validateDraft(draft: SurfaceDraft, modelIsLocked: boolean): string | null {
  const isCustom =
    !modelIsLocked && (draft.model === CUSTOM_MODEL || draft.customModel.trim().length > 0);
  if (isCustom && !draft.customModel.trim()) return 'Enter the model ID first.';
  if (!modelIsLocked && !isCustom && !draft.model.trim()) return 'Choose a model first.';
  if (isCustom && !draft.customConfirmed) {
    return "Tick the box to say you know this model isn't one we've tested.";
  }
  if (!Number.isFinite(Number(draft.temperature))) return 'Temperature must be a number.';
  if (!Number.isFinite(Number(draft.timeoutSeconds))) return 'The time limit must be a number.';
  if (draft.maxTokens.trim() && !Number.isInteger(Number(draft.maxTokens))) {
    return 'The longest answer must be a whole number.';
  }
  return null;
}

function explainRefusal(error: unknown): string {
  const locked = parseLockedByEnv(error);
  if (locked) {
    const names = locked.fields.map(field => field.env_var ?? field.field).join(', ');
    return names
      ? `${names} is set on the server, so change it there.`
      : 'This is set on the server, so change it there.';
  }
  return failureReason(error);
}

const lockNote = (field: LLMConfigValueField) =>
  field.locked_by_env && field.env_var ? <ServerOwnedNote envVar={field.env_var} /> : undefined;

function TestResult({ result }: { result: LLMTestResult }) {
  if (!result.valid) {
    return (
      <SettingsProblem>
        It didn't answer. {result.error ?? result.status.replace(/_/g, ' ')}
      </SettingsProblem>
    );
  }
  const tokens = (result.input_tokens ?? 0) + (result.output_tokens ?? 0);
  return (
    <output className="block font-semibold text-sc-green">
      It works. It answered in {Math.round(result.latency_ms)} ms
      {tokens > 0 && ` and used ${tokens.toLocaleString('en-US')} tokens`}.
    </output>
  );
}

/** One job and the model that does it. */
export function LLMSurfaceRow({
  job,
  surface,
  entries,
}: {
  job: Job;
  surface: LLMSurfaceSettings;
  entries: AIModelEntry[];
}) {
  const updateSurface = useUpdateLLMSurface();
  const testSurface = useTestLLMSurface();
  const saved = useMemo(() => createDraft(surface, entries), [surface, entries]);
  const [draft, setDraft] = useState<SurfaceDraft>(saved);
  const [tuning, setTuning] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<LLMTestResult | null>(null);

  useEffect(() => {
    setDraft(saved);
    setSaveError(null);
  }, [saved]);

  const recommended = recommendedModel(entries, draft.provider, job.useCase);
  const modelIsCustom =
    draft.model === CUSTOM_MODEL ||
    (!!draft.model && !isCuratedModel(entries, draft.provider, draft.model));
  const isDirty = (Object.keys(saved) as (keyof SurfaceDraft)[]).some(
    key => key !== 'customConfirmed' && draft[key] !== saved[key]
  );
  const needsKey = surface.provider.value !== 'bedrock' && !surface.api_key.configured;
  const id = (field: string) => `${job.id}-${field}`;

  const update = (patch: Partial<SurfaceDraft>) => {
    setDraft(current => ({ ...current, ...patch }));
    setSaveError(null);
  };

  const changeProvider = (provider: LLMProviderName) => {
    if (surface.model.locked_by_env) return update({ provider });
    const model = recommendedModel(entries, provider, job.useCase)?.alias ?? '';
    update({ provider, model, customModel: '', customConfirmed: false });
  };

  const changeModel = (model: string) => {
    if (model !== CUSTOM_MODEL) return update({ model, customModel: '', customConfirmed: false });
    update({ model, customModel: saved.customModel, customConfirmed: false });
    setTuning(true);
  };

  const save = async (event: FormEvent) => {
    event.preventDefault();
    const problem = validateDraft(draft, surface.model.locked_by_env);
    if (problem) {
      setSaveError(problem);
      return;
    }
    try {
      const response = await updateSurface.mutateAsync({
        surface: job.id,
        request: buildRequest(draft, surface),
      });
      toast.success(`Saved the model for ${job.label}`);
      if (response.warning === 'unverified_model') {
        toast.warning("Sibyl hasn't been tested with that model");
      }
    } catch (error) {
      setSaveError(explainRefusal(error));
    }
  };

  const test = async () => {
    try {
      setTestResult(await testSurface.mutateAsync(job.id));
    } catch (error) {
      toast.error("Couldn't run the test", { description: failureReason(error) });
    }
  };

  return (
    <form onSubmit={save} className="flex flex-col gap-5 bg-sc-bg-elevated px-5.5 py-5">
      <div className="flex flex-wrap items-start justify-between gap-x-8 gap-y-3">
        <div className="min-w-0 flex-[1_1_16rem]">
          <h3 className="text-xl font-semibold font-wide">{job.label}</h3>
          <p className="text-sc-fg-muted">
            {job.hint}
            {surface.provider.value === 'bedrock' &&
              ' Signs in with the AWS credentials on the server.'}
          </p>
          {needsKey && (
            <p className="font-semibold text-sc-yellow">
              {PROVIDER_NAMES[providerOf(surface.provider.value)]} needs a key first.
            </p>
          )}
        </div>
        <Button
          variant="secondary"
          onClick={test}
          loading={testSurface.isPending}
          aria-label={`test ${job.label}`}
        >
          test
        </Button>
      </div>

      <div className="grid gap-5 sm:grid-cols-[13rem_minmax(0,1fr)]">
        <SettingsField label="provider" hint={lockNote(surface.provider)}>
          <Select
            value={draft.provider}
            onValueChange={value => changeProvider(value as LLMProviderName)}
            disabled={surface.provider.locked_by_env}
          >
            <SelectTrigger aria-label={`provider for ${job.label}`}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {PROVIDERS.map(provider => (
                <SelectItem key={provider} value={provider}>
                  {PROVIDER_NAMES[provider]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </SettingsField>
        <SettingsField label="model" hint={lockNote(surface.model)}>
          <Select
            value={modelIsCustom ? CUSTOM_MODEL : draft.model}
            onValueChange={changeModel}
            disabled={surface.model.locked_by_env}
          >
            <SelectTrigger
              className="[&>span]:min-w-0 [&>span]:truncate"
              aria-label={`model for ${job.label}`}
            >
              <SelectValue placeholder="choose a model" />
            </SelectTrigger>
            <SelectContent>
              {modelsForProvider(entries, draft.provider).map(model => (
                <SelectItem key={model.alias} value={model.alias}>
                  {model.alias}
                  {model.alias === recommended?.alias ? ' (recommended)' : ''}
                </SelectItem>
              ))}
              <SelectItem value={CUSTOM_MODEL}>{draft.customModel || 'another model'}</SelectItem>
            </SelectContent>
          </Select>
        </SettingsField>
      </div>

      <button
        type="button"
        onClick={() => setTuning(open => !open)}
        aria-expanded={tuning}
        aria-controls={id('tuning')}
        className="min-h-11 self-start font-semibold text-sc-fg-muted underline underline-offset-4 hover:text-sc-fg-primary"
      >
        {tuning ? 'hide fine tuning' : 'fine tuning'}
      </button>
      <div id={id('tuning')} hidden={!tuning} className="flex flex-col gap-5">
        <div className="grid gap-5 sm:grid-cols-3">
          <SettingsField
            label="temperature"
            htmlFor={id('temperature')}
            hint={lockNote(surface.temperature) ?? '0 gives the steadiest answers.'}
          >
            <Input
              id={id('temperature')}
              type="number"
              min={0}
              max={2}
              step={0.1}
              value={draft.temperature}
              onChange={event => update({ temperature: event.target.value })}
              disabled={surface.temperature.locked_by_env}
            />
          </SettingsField>
          <SettingsField
            label="longest answer"
            htmlFor={id('max-tokens')}
            hint={lockNote(surface.max_tokens) ?? 'In tokens. Empty leaves it to the provider.'}
          >
            <Input
              id={id('max-tokens')}
              type="number"
              min={1}
              step={1}
              value={draft.maxTokens}
              onChange={event => update({ maxTokens: event.target.value })}
              disabled={surface.max_tokens.locked_by_env}
            />
          </SettingsField>
          <SettingsField
            label="time limit"
            htmlFor={id('timeout')}
            hint={lockNote(surface.timeout_seconds) ?? 'In seconds.'}
          >
            <Input
              id={id('timeout')}
              type="number"
              min={1}
              step={1}
              value={draft.timeoutSeconds}
              onChange={event => update({ timeoutSeconds: event.target.value })}
              disabled={surface.timeout_seconds.locked_by_env}
            />
          </SettingsField>
        </div>
        {!surface.model.locked_by_env && (
          <>
            <SettingsField
              label="another model"
              htmlFor={id('custom-model')}
              hint={`Any ${PROVIDER_NAMES[draft.provider]} model ID, for one that isn't in the list.`}
            >
              <Input
                id={id('custom-model')}
                value={draft.customModel}
                onChange={event =>
                  update({
                    customModel: event.target.value,
                    model: CUSTOM_MODEL,
                    customConfirmed: false,
                  })
                }
              />
            </SettingsField>
            {modelIsCustom && (
              <Checkbox
                checked={draft.customConfirmed}
                onCheckedChange={checked => update({ customConfirmed: checked === true })}
                label="I know Sibyl hasn't been tested with this model"
              />
            )}
          </>
        )}
      </div>

      {saveError && <SettingsProblem>{saveError}</SettingsProblem>}
      {testResult && <TestResult result={testResult} />}
      {isDirty && (
        <div className="flex flex-wrap gap-1">
          <Button type="submit" loading={updateSurface.isPending}>
            save
          </Button>
          <Button variant="ghost" onClick={() => update(saved)}>
            undo changes
          </Button>
        </div>
      )}
    </form>
  );
}
