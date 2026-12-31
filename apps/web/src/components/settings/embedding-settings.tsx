'use client';

import { type FormEvent, useState } from 'react';
import { toast } from 'sonner';
import { PROVIDER_NAMES } from '@/components/settings/llm-models';
import { ServerOwnedNote, SettingsField, SettingsForm } from '@/components/settings/primitives';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { SettingsResponse, UpdateSettingsRequest } from '@/lib/api';
import { parseLockedByEnv } from '@/lib/api/errors';
import { useUpdateSettings } from '@/lib/hooks';

type EmbeddingProvider = 'openai' | 'gemini' | 'bedrock';

const MODELS: Record<EmbeddingProvider, string> = {
  openai: 'text-embedding-3-small',
  gemini: 'gemini-embedding-2',
  bedrock: 'cohere.embed-v4:0',
};

const PROVIDERS = Object.keys(MODELS) as EmbeddingProvider[];

const INDEXES = [
  {
    label: 'searching sources',
    provider: 'embedding_provider',
    model: 'embedding_model',
    size: 'embedding_dimensions',
    defaultSize: '1536',
  },
  {
    label: 'searching memories',
    provider: 'graph_embedding_provider',
    model: 'graph_embedding_model',
    size: 'graph_embedding_dimensions',
    defaultSize: '1024',
  },
] as const;

type Index = (typeof INDEXES)[number];
type Values = Record<Index['provider'] | Index['model'] | Index['size'], string>;

function savedValues(settings: SettingsResponse): Values {
  const read = (key: string) => settings.settings[key]?.value;
  const values = {} as Values;
  for (const index of INDEXES) {
    const provider = PROVIDERS.find(name => name === read(index.provider)) ?? 'openai';
    values[index.provider] = provider;
    values[index.model] = read(index.model) ?? MODELS[provider];
    values[index.size] = read(index.size) ?? index.defaultSize;
  }
  return values;
}

function IndexFields({
  index,
  values,
  lockedBy,
  onChange,
}: {
  index: Index;
  values: Values;
  lockedBy: (key: keyof Values) => string | undefined;
  onChange: (changes: Partial<Values>) => void;
}) {
  const hint = (key: keyof Values) => {
    const envVar = lockedBy(key);
    return envVar && <ServerOwnedNote envVar={envVar} />;
  };
  return (
    <fieldset>
      <legend className="mb-4 text-xl font-semibold font-wide">{index.label}</legend>
      <div className="grid gap-5 sm:grid-cols-[13rem_minmax(0,1fr)_7rem]">
        <SettingsField label="provider" hint={hint(index.provider)}>
          <Select
            value={values[index.provider]}
            disabled={Boolean(lockedBy(index.provider))}
            onValueChange={value =>
              onChange({
                [index.provider]: value,
                ...(!lockedBy(index.model) && {
                  [index.model]: MODELS[value as EmbeddingProvider],
                }),
              })
            }
          >
            <SelectTrigger aria-label={`provider for ${index.label}`}>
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
        <SettingsField label="model" hint={hint(index.model)}>
          <Input
            value={values[index.model]}
            disabled={Boolean(lockedBy(index.model))}
            onChange={event => onChange({ [index.model]: event.target.value })}
            aria-label={`model for ${index.label}`}
          />
        </SettingsField>
        <SettingsField label="size" hint={hint(index.size)}>
          <Input
            type="number"
            min={128}
            max={3072}
            step={1}
            value={values[index.size]}
            disabled={Boolean(lockedBy(index.size))}
            onChange={event => onChange({ [index.size]: event.target.value })}
            aria-label={`size for ${index.label}`}
          />
        </SettingsField>
      </div>
    </fieldset>
  );
}

/** The models that turn text into something search can compare. */
export function EmbeddingSettings({ settings }: { settings: SettingsResponse }) {
  const [edits, setEdits] = useState<Partial<Values>>({});
  const updateSettings = useUpdateSettings();
  const saved = savedValues(settings);
  const values: Values = { ...saved, ...edits };

  const lockedBy = (key: keyof Values): string | undefined => {
    const setting = settings.settings[key];
    return setting?.locked_by_env ? (setting.env_var ?? undefined) : undefined;
  };
  const changed = (Object.keys(values) as (keyof Values)[]).filter(
    key => !lockedBy(key) && values[key].trim() !== saved[key].trim()
  );

  const save = async (event: FormEvent) => {
    event.preventDefault();
    const request: Record<string, string | number> = {};
    for (const key of changed) {
      const value = values[key].trim();
      if (key === 'embedding_dimensions' || key === 'graph_embedding_dimensions') {
        const size = Number(value);
        if (!Number.isInteger(size) || size < 128 || size > 3072) {
          toast.error('Size must be a whole number from 128 to 3072');
          return;
        }
        request[key] = size;
      } else if (!value) {
        toast.error('Enter a model');
        return;
      } else {
        request[key] = value;
      }
    }
    try {
      await updateSettings.mutateAsync(request as UpdateSettingsRequest);
      toast.success('Search models saved');
    } catch (error) {
      const variables = parseLockedByEnv(error)?.fields.map(field => field.env_var ?? field.field);
      toast.error(
        variables?.length
          ? `${variables.join(', ')} is set on the server, so change it there`
          : "Couldn't save the search models"
      );
    }
  };

  return (
    <SettingsForm onSubmit={save}>
      {INDEXES.map(index => (
        <IndexFields
          key={index.model}
          index={index}
          values={values}
          lockedBy={lockedBy}
          onChange={changes => setEdits(current => ({ ...current, ...changes }))}
        />
      ))}
      {changed.length > 0 && (
        <p className="bg-fill-yellow px-4.5 py-4 text-lg font-medium text-fill-ink">
          After this, Sibyl prepares everything it knows for search again, in the background. That
          calls your provider for every stored text. Until it is done, search finds less.
        </p>
      )}
      <div className="flex flex-wrap gap-1">
        <Button type="submit" disabled={changed.length === 0} loading={updateSettings.isPending}>
          save search models
        </Button>
        {changed.length > 0 && (
          <Button variant="ghost" onClick={() => setEdits({})}>
            undo changes
          </Button>
        )}
      </div>
    </SettingsForm>
  );
}
