import { beforeEach, describe, expect, it, vi } from 'vitest';
import type {
  AIModelEntry,
  LLMConfigSource,
  LLMProviderName,
  LLMSurface,
  LLMSurfaceSettings,
} from '@/lib/api/admin';
import llmRefusal from '@/test/fixtures/api/llm-locked-by-env-409.json';
import { render, screen } from '@/test/utils';
import { LLMSurfaceRow } from './llm-surface-row';

const hooks = vi.hoisted(() => ({
  useTestLLMSurface: vi.fn(),
  useUpdateLLMSurface: vi.fn(),
}));

const toast = vi.hoisted(() => ({
  error: vi.fn(),
  success: vi.fn(),
  warning: vi.fn(),
}));

vi.mock('@/lib/hooks/admin', () => hooks);
vi.mock('sonner', () => ({ toast }));

function valueField(value: string | number | null, source: LLMConfigSource = 'default') {
  return {
    value,
    source,
    locked_by_env: source === 'env',
    env_var: source === 'env' ? 'SIBYL_LLM_CRAWLER_MODEL' : null,
  };
}

function secretField(configured = true, source: LLMConfigSource = 'db') {
  return {
    configured,
    source,
    locked_by_env: source === 'env',
    env_var: source === 'env' ? 'SIBYL_ANTHROPIC_API_KEY' : null,
    masked: configured ? 'sk-...test' : null,
  };
}

function surface(
  id: LLMSurface,
  provider: LLMProviderName,
  model: string,
  modelSource: LLMConfigSource = 'default'
): LLMSurfaceSettings {
  return {
    surface: id,
    provider: valueField(provider),
    model: valueField(model, modelSource),
    temperature: valueField(0),
    max_tokens: valueField(null),
    timeout_seconds: valueField(60),
    api_key: secretField(true),
    cached_at: null,
  };
}

function model(alias: string, provider: LLMProviderName, useCases: string[]): AIModelEntry {
  return {
    alias,
    snapshot: `${alias}-snapshot`,
    kind: 'llm',
    provider,
    provider_model_id: `${alias}-provider`,
    pydantic_ai_model_class: 'TestModel',
    use_cases: useCases,
    capabilities: ['structured_output'],
    max_output_tokens: 8192,
    embedding_dimensions: null,
    default_temperature: 0,
    input_cost_per_mtok_usd: 1,
    output_cost_per_mtok_usd: 5,
    cost_source_url: 'https://example.test',
    last_verified_at: '2026-05-15T00:00:00Z',
    deprecated_after: null,
    warning: null,
  };
}

const entries = [
  {
    ...model('claude-haiku-4-5', 'anthropic', ['default', 'extraction']),
    platform_model_ids: { bedrock: 'anthropic.claude-haiku-4-5-20251001-v1:0' },
  },
  model('claude-sonnet-4-6', 'anthropic', ['synthesis']),
  model('gemini-3-flash', 'gemini', ['extraction']),
];

function renderCrawler(testSurface = surface('crawler', 'anthropic', 'claude-haiku-4-5')) {
  return render(
    <LLMSurfaceRow
      job={{
        id: 'crawler',
        label: 'reading sources',
        hint: 'Finds facts in pages.',
        useCase: 'extraction',
      }}
      surface={testSurface}
      entries={entries}
    />
  );
}

describe('LLMSurfaceRow', () => {
  let updateMutateAsync: ReturnType<typeof vi.fn>;
  let testMutateAsync: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    updateMutateAsync = vi.fn().mockResolvedValue({
      warning: null,
      surface: surface('crawler', 'gemini', 'gemini-3-flash'),
    });
    testMutateAsync = vi.fn().mockResolvedValue({
      surface: 'crawler',
      provider: 'anthropic',
      model: 'claude-haiku-4-5',
      status: 'valid',
      valid: true,
      latency_ms: 42,
      parsed_output: { ok: true, summary: 'ready' },
      input_tokens: 3,
      output_tokens: 4,
      error: null,
    });

    hooks.useUpdateLLMSurface.mockReturnValue({
      mutateAsync: updateMutateAsync,
      isPending: false,
    });
    hooks.useTestLLMSurface.mockReturnValue({
      mutateAsync: testMutateAsync,
      isPending: false,
    });
    toast.error.mockReset();
    toast.success.mockReset();
    toast.warning.mockReset();
  });

  it('names the job and says nothing about a key that is there', () => {
    renderCrawler();

    expect(screen.getByRole('heading', { name: 'reading sources' })).toBeInTheDocument();
    expect(screen.getByText('Finds facts in pages.')).toBeInTheDocument();
    expect(screen.queryByText(/needs a key/)).not.toBeInTheDocument();
  });

  it('says when the provider still needs a key', () => {
    renderCrawler({
      ...surface('crawler', 'anthropic', 'claude-haiku-4-5'),
      api_key: secretField(false, 'default'),
    });

    expect(screen.getByText('Anthropic needs a key first.')).toBeInTheDocument();
  });

  it('saves changed routing through the LLM settings mutation', async () => {
    const { user } = renderCrawler();

    await user.click(screen.getAllByRole('combobox')[0]);
    await user.click(await screen.findByRole('option', { name: 'Gemini' }));
    await user.click(screen.getByRole('button', { name: 'save' }));

    expect(updateMutateAsync).toHaveBeenCalledWith({
      surface: 'crawler',
      request: {
        provider: 'gemini',
        model: 'gemini-3-flash',
        temperature: 0,
        timeout_seconds: 60,
      },
    });
  });

  it('names the deployment variable when the server refuses a change', async () => {
    // The exact body the API sends, pinned by apps/api/tests/test_locked_by_env_contract.py.
    updateMutateAsync.mockRejectedValue(new Error(JSON.stringify(llmRefusal)));
    const { user } = renderCrawler();

    await user.click(screen.getAllByRole('combobox')[0]);
    await user.click(await screen.findByRole('option', { name: 'Gemini' }));
    await user.click(screen.getByRole('button', { name: 'save' }));

    expect(
      await screen.findByText('SIBYL_LLM_CRAWLER_MODEL is set on the server, so change it there.')
    ).toBeInTheDocument();
  });

  it('shows the message of any other refusal instead of the raw body', async () => {
    updateMutateAsync.mockRejectedValue(
      new Error(
        JSON.stringify({ error: 'forbidden', message: 'Global admin required', request_id: 'r' })
      )
    );
    const { user } = renderCrawler();

    await user.click(screen.getAllByRole('combobox')[0]);
    await user.click(await screen.findByRole('option', { name: 'Gemini' }));
    await user.click(screen.getByRole('button', { name: 'save' }));

    expect(await screen.findByText('Global admin required.')).toBeInTheDocument();
  });

  it('runs a surface test and renders latency plus token counts', async () => {
    const { user } = renderCrawler();

    await user.click(screen.getByRole('button', { name: 'test reading sources' }));

    expect(testMutateAsync).toHaveBeenCalledWith('crawler');
    expect(await screen.findByRole('status')).toHaveTextContent(
      'It works. It answered in 42 ms and used 7 tokens.'
    );
  });

  it('routes Claude through Amazon Bedrock without asking for a key', async () => {
    const { user } = renderCrawler();

    await user.click(screen.getAllByRole('combobox')[0]);
    await user.click(await screen.findByRole('option', { name: 'Amazon Bedrock' }));
    await user.click(screen.getByRole('button', { name: 'save' }));

    expect(updateMutateAsync).toHaveBeenCalledWith({
      surface: 'crawler',
      request: {
        provider: 'bedrock',
        model: 'claude-haiku-4-5',
        temperature: 0,
        timeout_seconds: 60,
      },
    });
  });

  it('shows AWS credentials instead of a key state for Bedrock surfaces', () => {
    const bedrock = surface('crawler', 'bedrock', 'claude-haiku-4-5');
    renderCrawler({ ...bedrock, api_key: secretField(false, 'default') });

    expect(screen.getByText(/AWS credentials on the server/)).toBeInTheDocument();
    expect(screen.queryByText(/needs a key/)).not.toBeInTheDocument();
  });

  it('saves the rest when the server sets one of the fields', async () => {
    const locked = surface('crawler', 'anthropic', 'a-model-of-our-own', 'env');
    const { user } = renderCrawler(locked);

    await user.click(screen.getByRole('button', { name: 'fine tuning' }));
    const limit = screen.getByLabelText('time limit');
    await user.clear(limit);
    await user.type(limit, '90');
    await user.click(screen.getByRole('button', { name: 'save' }));

    expect(updateMutateAsync).toHaveBeenCalledWith({
      surface: 'crawler',
      request: { provider: 'anthropic', temperature: 0, timeout_seconds: 90 },
    });
  });

  it('removes the saved value of a field that was emptied', async () => {
    const { user } = renderCrawler({
      ...surface('crawler', 'anthropic', 'claude-haiku-4-5'),
      temperature: valueField(0.7, 'db'),
      max_tokens: valueField(4096, 'db'),
    });

    await user.click(screen.getByRole('button', { name: 'fine tuning' }));
    await user.clear(screen.getByLabelText('temperature'));
    await user.clear(screen.getByLabelText('longest answer'));
    await user.click(screen.getByRole('button', { name: 'save' }));

    expect(updateMutateAsync).toHaveBeenCalledWith({
      surface: 'crawler',
      request: {
        provider: 'anthropic',
        model: 'claude-haiku-4-5',
        temperature: null,
        max_tokens: null,
        timeout_seconds: 60,
      },
    });
  });

  it('says in words why a test did not run', async () => {
    testMutateAsync.mockRejectedValue(
      new Error(
        JSON.stringify({ error: 'forbidden', message: 'Global admin required', request_id: 'r' })
      )
    );
    const { user } = renderCrawler();

    await user.click(screen.getByRole('button', { name: 'test reading sources' }));

    expect(toast.error).toHaveBeenCalledWith("Couldn't run the test", {
      description: 'Global admin required.',
    });
  });

  it('disables environment-locked fields', () => {
    renderCrawler(surface('crawler', 'anthropic', 'claude-haiku-4-5', 'env'));

    expect(screen.getAllByRole('combobox')[1]).toBeDisabled();
    expect(screen.getByText('SIBYL_LLM_CRAWLER_MODEL')).toBeInTheDocument();
  });

  it('leaves a fixed model alone when the provider changes', async () => {
    const { user } = renderCrawler(surface('crawler', 'anthropic', 'claude-haiku-4-5', 'env'));

    await user.click(screen.getAllByRole('combobox')[0]);
    await user.click(await screen.findByRole('option', { name: 'Amazon Bedrock' }));
    await user.click(screen.getByRole('button', { name: 'save' }));

    // The server refuses a request that names a field it owns, even unchanged.
    expect(updateMutateAsync).toHaveBeenCalledWith({
      surface: 'crawler',
      request: { provider: 'bedrock', temperature: 0, timeout_seconds: 60 },
    });
  });

  it("asks before saving a model Sibyl hasn't been tested with", async () => {
    const { user } = renderCrawler();

    await user.click(screen.getByRole('button', { name: 'fine tuning' }));
    await user.type(screen.getByLabelText('another model'), 'claude-next');
    await user.click(screen.getByRole('button', { name: 'save' }));
    expect(updateMutateAsync).not.toHaveBeenCalled();

    await user.click(screen.getByRole('checkbox'));
    await user.click(screen.getByRole('button', { name: 'save' }));
    expect(updateMutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({ request: expect.objectContaining({ model: 'claude-next' }) })
    );
  });
});
