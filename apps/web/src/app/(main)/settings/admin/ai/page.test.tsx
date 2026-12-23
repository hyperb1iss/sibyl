import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { LLMSettingsResponse, SettingInfo, SettingsResponse } from '@/lib/api';
import settingsRefusal from '@/test/fixtures/api/settings-locked-by-env-409.json';
import { render, screen } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useDeleteSetting: vi.fn(),
  useLLMRegistry: vi.fn(),
  useLLMSettings: vi.fn(),
  useSettings: vi.fn(),
  useUpdateLLMSurface: vi.fn(),
  useUpdateSettings: vi.fn(),
  useValidateApiKeys: vi.fn(),
}));

const toast = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
}));

vi.mock('@/lib/hooks', () => hooks);
vi.mock('@/lib/hooks/admin', () => ({
  useTestLLMSurface: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUpdateLLMSurface: hooks.useUpdateLLMSurface,
}));
vi.mock('sonner', () => ({ toast }));

import AIModelsPage from './page';

function plain(value: string): SettingInfo {
  return { configured: true, source: 'database', is_secret: false, masked: null, value };
}

function ownedBy(envVar: string, value: string): SettingInfo {
  return {
    configured: true,
    source: 'environment',
    is_secret: false,
    masked: null,
    value,
    locked_by_env: true,
    env_var: envVar,
  };
}

/** What a default Helm install reports: the document model and size are pinned. */
function helmDefaults(): SettingsResponse {
  return {
    settings: {
      openai_api_key: {
        configured: true,
        source: 'environment',
        is_secret: true,
        masked: 'sk-...7890',
        value: null,
        locked_by_env: true,
        env_var: 'SIBYL_OPENAI_API_KEY',
      },
      embedding_provider: plain('openai'),
      embedding_model: ownedBy('SIBYL_EMBEDDING_MODEL', 'text-embedding-3-small'),
      embedding_dimensions: ownedBy('SIBYL_EMBEDDING_DIMENSIONS', '1536'),
      graph_embedding_provider: plain('openai'),
      graph_embedding_model: plain('text-embedding-3-small'),
      graph_embedding_dimensions: plain('1024'),
    },
  };
}

function surfacesOn(provider: string, configured: boolean): LLMSettingsResponse {
  const field = (value: string | number | null) => ({
    value,
    source: 'db' as const,
    locked_by_env: false,
    env_var: null,
  });
  const surfaces = Object.fromEntries(
    ['default', 'crawler', 'memory', 'synthesis'].map(surface => [
      surface,
      {
        surface,
        provider: field(provider),
        model: field('a-model'),
        temperature: field(0),
        max_tokens: field(null),
        timeout_seconds: field(60),
        api_key: { ...field(null), configured, masked: null },
        cached_at: null,
      },
    ])
  );
  return { scope: 'instance_wide', surfaces } as unknown as LLMSettingsResponse;
}

describe('AIModelsPage', () => {
  let mutateAsync: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    toast.success.mockReset();
    toast.error.mockReset();
    toast.info.mockReset();
    mutateAsync = vi.fn().mockResolvedValue({ updated: [], validation: {} });
    hooks.useSettings.mockReturnValue({ data: helmDefaults(), isLoading: false });
    hooks.useLLMSettings.mockReturnValue({
      data: surfacesOn('anthropic', false),
      isLoading: false,
    });
    hooks.useUpdateLLMSurface.mockReturnValue({ mutateAsync: vi.fn(), isPending: false });
    hooks.useLLMRegistry.mockReturnValue({ data: { entries: [] } });
    hooks.useValidateApiKeys.mockReturnValue({
      data: undefined,
      refetch: vi.fn(),
      isLoading: false,
    });
    hooks.useUpdateSettings.mockReturnValue({ mutateAsync, isPending: false, data: undefined });
    hooks.useDeleteSetting.mockReturnValue({ mutateAsync: vi.fn(), isPending: false });
  });

  it('shows settings the deployment owns as read-only and names their variables', () => {
    render(<AIModelsPage />);

    const model = screen.getByLabelText('model for searching sources');
    const dimensions = screen.getByLabelText('size for searching sources');
    expect(model).toBeDisabled();
    expect(model).toHaveValue('text-embedding-3-small');
    expect(dimensions).toBeDisabled();
    expect(dimensions).toHaveValue(1536);
    expect(screen.getByText('SIBYL_EMBEDDING_MODEL')).toBeInTheDocument();
    expect(screen.getByText('SIBYL_EMBEDDING_DIMENSIONS')).toBeInTheDocument();
    expect(screen.getByLabelText('model for searching memories')).toBeEnabled();
    expect(screen.getByLabelText('size for searching memories')).toBeEnabled();
  });

  it('saves only the fields that changed, never a deployment-owned one', async () => {
    const { user } = render(<AIModelsPage />);
    await user.click(screen.getByRole('button', { name: 'search models' }));

    const graphModel = screen.getByLabelText('model for searching memories');
    await user.clear(graphModel);
    await user.type(graphModel, 'text-embedding-3-large');
    await user.click(screen.getByRole('button', { name: 'save search models' }));

    expect(mutateAsync).toHaveBeenCalledTimes(1);
    expect(mutateAsync).toHaveBeenCalledWith({ graph_embedding_model: 'text-embedding-3-large' });
    expect(toast.success).toHaveBeenCalledWith('Search models saved');
  });

  it('has nothing to save until something changes', async () => {
    const { user } = render(<AIModelsPage />);
    await user.click(screen.getByRole('button', { name: 'search models' }));

    expect(screen.getByRole('button', { name: 'save search models' })).toBeDisabled();
    expect(screen.queryByText(/crawl your sources again/)).not.toBeInTheDocument();

    await user.type(screen.getByLabelText('model for searching memories'), '-v2');

    expect(screen.getByRole('button', { name: 'save search models' })).toBeEnabled();
    expect(screen.getByText(/crawl your sources again/)).toBeInTheDocument();
  });

  it('names the deployment variable when the server refuses a change', async () => {
    // The exact body the API sends, pinned by apps/api/tests/test_locked_by_env_contract.py.
    mutateAsync.mockRejectedValue(new Error(JSON.stringify(settingsRefusal)));
    const { user } = render(<AIModelsPage />);
    await user.click(screen.getByRole('button', { name: 'search models' }));

    const graphModel = screen.getByLabelText('model for searching memories');
    await user.clear(graphModel);
    await user.type(graphModel, 'gemini-embedding-2');
    await user.click(screen.getByRole('button', { name: 'save search models' }));

    expect(toast.error).toHaveBeenCalledWith(
      'SIBYL_EMBEDDING_MODEL is set on the server, so change it there'
    );
  });

  it('offers no edit for a provider key the deployment owns', () => {
    render(<AIModelsPage />);

    expect(screen.getByText('SIBYL_OPENAI_API_KEY')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'add the Anthropic key' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'add the Gemini key' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /the OpenAI key/ })).not.toBeInTheDocument();
  });

  it('shows just enough of a key to tell which one it is', () => {
    render(<AIModelsPage />);

    expect(screen.getByText(/Its key is sk-\.\.\.7890\./)).toBeInTheDocument();
  });

  it('leads with the provider that still needs a key', () => {
    render(<AIModelsPage />);

    expect(
      screen.getByRole('heading', { level: 1, name: 'Anthropic needs a key.' })
    ).toBeInTheDocument();
  });

  it('keeps a refused key in the dialog and says why', async () => {
    mutateAsync.mockResolvedValue({
      updated: [],
      validation: { anthropic_api_key: { valid: false, error: 'Invalid API key' } },
    });
    const { user } = render(<AIModelsPage />);

    await user.click(screen.getByRole('button', { name: 'add the Anthropic key' }));
    await user.type(screen.getByLabelText('Anthropic API key'), 'not-a-key');
    await user.click(screen.getByRole('button', { name: 'save key' }));

    expect(mutateAsync).toHaveBeenCalledWith({ anthropic_api_key: 'not-a-key' });
    expect(await screen.findByText('Invalid API key')).toBeInTheDocument();
    expect(toast.success).not.toHaveBeenCalled();
  });

  describe('checking keys', () => {
    const check = (result: object) => {
      hooks.useLLMSettings.mockReturnValue({ data: surfacesOn('openai', true), isLoading: false });
      hooks.useValidateApiKeys.mockReturnValue({
        refetch: vi.fn().mockResolvedValue({
          data: { openai_valid: true, anthropic_valid: false, gemini_valid: false, ...result },
        }),
        isFetching: false,
      });
    };

    it('passes when the only keys there are work', async () => {
      check({});
      const { user } = render(<AIModelsPage />);

      await user.click(screen.getByRole('button', { name: 'check keys' }));

      expect(toast.success).toHaveBeenCalledWith('Every key works');
      expect(screen.getByRole('heading', { level: 1, name: 'models are ready.' })).toBeVisible();
    });

    it('names the provider whose key fails', async () => {
      check({ openai_valid: false, openai_error: 'Key revoked' });
      const { user } = render(<AIModelsPage />);

      await user.click(screen.getByRole('button', { name: 'check keys' }));

      expect(toast.error).toHaveBeenCalledWith("OpenAI isn't working.");
      expect(await screen.findByText('Key revoked')).toBeInTheDocument();
    });
  });
});
