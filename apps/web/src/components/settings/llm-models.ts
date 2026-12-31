import type {
  AIModelEntry,
  LLMProviderName,
  LLMSettingsResponse,
  LLMSurface,
  SettingsResponse,
  UpdateLLMSurfaceRequest,
} from '@/lib/api';

export const PROVIDER_NAMES: Record<LLMProviderName, string> = {
  anthropic: 'Anthropic',
  openai: 'OpenAI',
  gemini: 'Gemini',
  bedrock: 'Amazon Bedrock',
};

export const PROVIDERS = Object.keys(PROVIDER_NAMES) as LLMProviderName[];

export interface Job {
  id: LLMSurface;
  label: string;
  hint: string;
  /** Which of the registry's use cases picks the recommended model. */
  useCase: string;
}

export const JOBS: Job[] = [
  {
    id: 'memory',
    label: 'reading memories',
    hint: 'Finds the people, tools and facts in what your agents save.',
    useCase: 'extraction',
  },
  {
    id: 'crawler',
    label: 'reading sources',
    hint: 'Finds the same in the documentation Sibyl reads.',
    useCase: 'extraction',
  },
  {
    id: 'synthesis',
    label: 'writing',
    hint: 'Turns memories into summaries and longer pages.',
    useCase: 'synthesis',
  },
  {
    id: 'default',
    label: 'checking setup',
    hint: 'Tells you whether models work at all. No other job uses it.',
    useCase: 'default',
  },
];

export function providerOf(value: unknown): LLMProviderName {
  return PROVIDERS.find(provider => provider === value) ?? 'anthropic';
}

export function modelsForProvider(entries: AIModelEntry[], provider: LLMProviderName) {
  // Bedrock serves registry models under their own aliases, mapped server-side.
  return entries.filter(
    entry =>
      entry.kind === 'llm' &&
      (entry.provider === provider || Boolean(entry.platform_model_ids?.[provider]))
  );
}

export function recommendedModel(
  entries: AIModelEntry[],
  provider: LLMProviderName,
  useCase: string
): AIModelEntry | undefined {
  const models = modelsForProvider(entries, provider);
  return (
    models.find(entry => entry.use_cases.includes(useCase)) ??
    models.find(entry => entry.use_cases.includes('default')) ??
    models[0]
  );
}

export function isCuratedModel(entries: AIModelEntry[], provider: LLMProviderName, model: string) {
  return modelsForProvider(entries, provider).some(
    entry => entry.alias === model || entry.snapshot === model || entry.provider_model_id === model
  );
}

/** What it takes to run every job on one provider, leaving alone what the server has fixed. */
export function switchPlan(
  llm: LLMSettingsResponse,
  provider: LLMProviderName,
  entries: AIModelEntry[]
): { surface: LLMSurface; request: UpdateLLMSurfaceRequest }[] {
  return JOBS.flatMap(job => {
    const current = llm.surfaces[job.id];
    const model = recommendedModel(entries, provider, job.useCase)?.alias;
    const fixed = current.provider.locked_by_env || current.model.locked_by_env;
    if (fixed || !model || current.provider.value === provider) return [];
    return [{ surface: job.id, request: { provider, model } }];
  });
}

const SEARCHES = ['embedding_provider', 'graph_embedding_provider'] as const;
const DEFAULT_SEARCH: LLMProviderName = 'openai';

export interface ProviderUse {
  jobs: Job[];
  search: boolean;
}

export function providerUse(
  provider: LLMProviderName,
  llm: LLMSettingsResponse,
  settings: SettingsResponse
): ProviderUse {
  return {
    jobs: JOBS.filter(job => llm.surfaces[job.id].provider.value === provider),
    search: SEARCHES.some(key => (settings.settings[key]?.value ?? DEFAULT_SEARCH) === provider),
  };
}

/** "Runs every job and search.", or what it could do when nothing needs it. */
export function describeUse({ jobs, search }: ProviderUse): string {
  const parts = jobs.length === JOBS.length ? ['every job'] : jobs.map(job => job.label);
  if (search) parts.push('search');
  if (parts.length === 0) return 'Not in use.';
  const last = parts.pop();
  return `Runs ${parts.length > 0 ? `${parts.join(', ')} and ` : ''}${last}.`;
}
