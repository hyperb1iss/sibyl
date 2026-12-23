import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';
import { ApiKeysStep } from './api-keys-step';

// Mock the hooks
const mockUseSettings = vi.fn();
const mockUseUpdateSettings = vi.fn();
const mockUseValidateApiKeys = vi.fn();

vi.mock('@/lib/hooks/admin', () => ({
  useSettings: () => mockUseSettings(),
  useUpdateSettings: () => mockUseUpdateSettings(),
  useValidateApiKeys: () => mockUseValidateApiKeys(),
}));

describe('ApiKeysStep', () => {
  const mockOnBack = vi.fn();
  const mockOnValidated = vi.fn();

  beforeEach(() => {
    mockOnBack.mockClear();
    mockOnValidated.mockClear();

    // Default mock implementations - no keys configured
    mockUseSettings.mockReturnValue({
      data: {
        settings: {
          openai_api_key: { configured: false, masked: null },
          anthropic_api_key: { configured: false, masked: null },
          gemini_api_key: { configured: false, masked: null },
        },
      },
    });

    mockUseUpdateSettings.mockReturnValue({
      mutateAsync: vi.fn(),
      isPending: false,
      isError: false,
      data: null,
    });

    mockUseValidateApiKeys.mockReturnValue({
      data: null,
      refetch: vi.fn(),
      isLoading: false,
    });
  });

  describe('Initial State', () => {
    it('leads with how many keys are missing', () => {
      render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      expect(screen.getByRole('heading', { name: 'two keys to go.' })).toBeInTheDocument();
    });

    it('shows disabled button when no keys entered', () => {
      render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      const button = screen.getByRole('button', { name: 'save key' });
      expect(button).toBeDisabled();
    });

    it('shows OpenAI, Gemini, and Anthropic input sections', () => {
      render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      // Check for input placeholders instead (more specific)
      expect(screen.getByPlaceholderText('sk-...')).toBeInTheDocument();
      expect(screen.getByPlaceholderText('AIza...')).toBeInTheDocument();
      expect(screen.getByPlaceholderText('sk-ant-...')).toBeInTheDocument();
    });
  });

  describe('Configured State', () => {
    it('shows Continue button when Anthropic and OpenAI are configured', () => {
      mockUseSettings.mockReturnValue({
        data: {
          settings: {
            openai_api_key: { configured: true, masked: 'sk-...abc123' },
            anthropic_api_key: { configured: true, masked: 'sk-ant-...xyz789' },
            gemini_api_key: { configured: false, masked: null },
          },
        },
      });

      render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      const continueButton = screen.getByRole('button', { name: /continue/i });
      expect(continueButton).toBeEnabled();
    });

    it('shows Continue button when Anthropic and Gemini are configured', () => {
      mockUseSettings.mockReturnValue({
        data: {
          settings: {
            openai_api_key: { configured: false, masked: null },
            anthropic_api_key: { configured: true, masked: 'sk-ant-...xyz789' },
            gemini_api_key: { configured: true, masked: 'AIza...abc123' },
          },
        },
      });

      render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      const continueButton = screen.getByRole('button', { name: /continue/i });
      expect(continueButton).toBeEnabled();
    });

    it('asks for the Anthropic key when only OpenAI is configured', () => {
      mockUseSettings.mockReturnValue({
        data: {
          settings: {
            openai_api_key: { configured: true, masked: 'sk-...abc123' },
            anthropic_api_key: { configured: false, masked: null },
            gemini_api_key: { configured: false, masked: null },
          },
        },
      });

      render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      expect(screen.getByRole('heading', { name: 'one key to go.' })).toBeInTheDocument();
      expect(screen.getByText(/now anthropic/i)).toBeInTheDocument();
    });

    it('asks for OpenAI or Gemini when only Anthropic is configured', () => {
      mockUseSettings.mockReturnValue({
        data: {
          settings: {
            openai_api_key: { configured: false, masked: null },
            anthropic_api_key: { configured: true, masked: 'sk-ant-...xyz789' },
            gemini_api_key: { configured: false, masked: null },
          },
        },
      });

      render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      expect(screen.getByRole('heading', { name: 'one key to go.' })).toBeInTheDocument();
      expect(screen.getByText(/now openai or gemini/i)).toBeInTheDocument();
    });
  });

  describe('Save Flow', () => {
    it('shows Save Key button when user enters a key', async () => {
      const { user } = render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      // Type in the OpenAI key input (password type, use placeholder)
      const openaiInput = screen.getByPlaceholderText('sk-...');
      await user.type(openaiInput, 'sk-test-key');

      // Button should change to "Save Key"
      expect(screen.getByRole('button', { name: /^save key$/i })).toBeEnabled();
    });

    it('shows "Save Keys" when both inputs have values', async () => {
      const { user } = render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      const openaiInput = screen.getByPlaceholderText('sk-...');
      const anthropicInput = screen.getByPlaceholderText('sk-ant-...');

      await user.type(openaiInput, 'sk-test-key');
      await user.type(anthropicInput, 'sk-ant-test-key');

      // Button should say "Save Keys" (plural)
      expect(screen.getByRole('button', { name: /save keys/i })).toBeEnabled();
    });
  });

  describe('After a save', () => {
    it('clears an accepted key and keeps a rejected one to fix', async () => {
      const mutateAsync = vi.fn().mockResolvedValue({
        updated: ['anthropic_api_key'],
        validation: {
          anthropic_api_key: { valid: true, error: null },
          openai_api_key: { valid: false, error: 'Rejected' },
        },
      });
      mockUseUpdateSettings.mockReturnValue({
        mutateAsync,
        isPending: false,
        isError: false,
        data: null,
      });
      const { user } = render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      await user.type(screen.getByLabelText('Anthropic API key'), 'one');
      await user.type(screen.getByLabelText('OpenAI API key'), 'two');
      await user.click(screen.getByRole('button', { name: 'save keys' }));

      expect(mutateAsync).toHaveBeenCalledWith(
        expect.objectContaining({ anthropic_api_key: 'one', openai_api_key: 'two' })
      );
      expect(screen.getByLabelText('Anthropic API key')).toHaveValue('');
      expect(screen.getByLabelText('OpenAI API key')).toHaveValue('two');
    });

    it('hides what is typed until asked', async () => {
      const { user } = render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );
      const input = screen.getByLabelText('Gemini API key');
      await user.type(input, 'three');
      expect(input).toHaveAttribute('type', 'password');

      await user.click(screen.getByRole('button', { name: 'Show Gemini API key' }));
      expect(input).toHaveAttribute('type', 'text');
    });
  });

  describe('Error Handling', () => {
    it('stays put when the save request fails', async () => {
      const mutateAsync = vi.fn().mockRejectedValue(new Error('offline'));
      mockUseUpdateSettings.mockReturnValue({
        mutateAsync,
        isPending: false,
        isError: false,
        data: null,
      });
      const { user } = render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      await user.type(screen.getByLabelText('OpenAI API key'), 'two');
      await user.click(screen.getByRole('button', { name: 'save key' }));

      expect(screen.getByLabelText('OpenAI API key')).toHaveValue('two');
      expect(mockOnValidated).not.toHaveBeenCalled();
    });

    it('shows error message on save failure', () => {
      mockUseUpdateSettings.mockReturnValue({
        mutateAsync: vi.fn(),
        isPending: false,
        isError: true,
        data: null,
      });

      render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      expect(screen.getByRole('alert')).toHaveTextContent(/didn't save/i);
    });
  });

  describe('Navigation', () => {
    it('calls onBack when Back button is clicked', async () => {
      const { user } = render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      await user.click(screen.getByRole('button', { name: /back/i }));
      expect(mockOnBack).toHaveBeenCalled();
    });

    it('calls onValidated when Continue is clicked with both keys configured', async () => {
      mockUseSettings.mockReturnValue({
        data: {
          settings: {
            openai_api_key: { configured: true, masked: 'sk-...abc123' },
            anthropic_api_key: { configured: true, masked: 'sk-ant-...xyz789' },
            gemini_api_key: { configured: false, masked: null },
          },
        },
      });

      const { user } = render(
        <ApiKeysStep initialStatus={undefined} onBack={mockOnBack} onValidated={mockOnValidated} />
      );

      await user.click(screen.getByRole('button', { name: /continue/i }));
      expect(mockOnValidated).toHaveBeenCalledWith(true);
    });
  });
});
