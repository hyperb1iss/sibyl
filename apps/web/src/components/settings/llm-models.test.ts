import { describe, expect, it } from 'vitest';
import type { AIModelEntry, LLMProviderName, LLMSettingsResponse, LLMSurface } from '@/lib/api';
import { describeUse, JOBS, providerUse, switchPlan } from './llm-models';

function model(alias: string, provider: LLMProviderName, useCases: string[]): AIModelEntry {
  return { alias, provider, kind: 'llm', use_cases: useCases } as AIModelEntry;
}

const entries = [
  model('haiku', 'anthropic', ['default', 'extraction']),
  model('sonnet', 'anthropic', ['synthesis']),
  model('flash', 'gemini', ['default']),
];

const field = (value: string, locked = false) => ({
  value,
  source: locked ? ('env' as const) : ('db' as const),
  locked_by_env: locked,
  env_var: locked ? 'SIBYL_LLM' : null,
});

function llm(
  providers: Partial<Record<LLMSurface, LLMProviderName>>,
  lockedModel?: LLMSurface
): LLMSettingsResponse {
  const surfaces = Object.fromEntries(
    JOBS.map(({ id }) => [
      id,
      {
        provider: field(providers[id] ?? 'anthropic'),
        model: field('some-model', id === lockedModel),
      },
    ])
  );
  return { scope: 'instance_wide', surfaces } as LLMSettingsResponse;
}

describe('switchPlan', () => {
  it('gives each job the model recommended for it', () => {
    const all = { memory: 'gemini', crawler: 'gemini', synthesis: 'gemini', default: 'gemini' };
    expect(
      switchPlan(llm(all as Record<LLMSurface, LLMProviderName>), 'anthropic', entries)
    ).toEqual([
      { surface: 'memory', request: { provider: 'anthropic', model: 'haiku' } },
      { surface: 'crawler', request: { provider: 'anthropic', model: 'haiku' } },
      { surface: 'synthesis', request: { provider: 'anthropic', model: 'sonnet' } },
      { surface: 'default', request: { provider: 'anthropic', model: 'haiku' } },
    ]);
  });

  it('skips jobs already there and jobs the server has fixed', () => {
    const plan = switchPlan(llm({ memory: 'gemini' }, 'synthesis'), 'gemini', entries);
    expect(plan.map(step => step.surface)).toEqual(['crawler', 'default']);
  });

  it('does nothing for a provider with no known models', () => {
    expect(switchPlan(llm({}), 'openai', entries)).toEqual([]);
  });
});

describe('describeUse', () => {
  const settings = (provider: string) => ({
    settings: {
      embedding_provider: {
        configured: true,
        source: 'database' as const,
        is_secret: false,
        masked: null,
        value: provider,
      },
    },
  });

  it('says what a provider does here', () => {
    const mixed = llm({ synthesis: 'openai' });
    expect(describeUse(providerUse('anthropic', llm({}), settings('openai')))).toBe(
      'Runs every job.'
    );
    expect(describeUse(providerUse('openai', mixed, settings('openai')))).toBe(
      'Runs writing and search.'
    );
    expect(describeUse(providerUse('gemini', mixed, settings('openai')))).toBe('Not in use.');
  });

  it('counts OpenAI as the search provider until one is chosen', () => {
    expect(providerUse('openai', llm({}), { settings: {} }).search).toBe(true);
  });
});
