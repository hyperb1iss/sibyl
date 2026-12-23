import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useSetupStatus: vi.fn(),
  useOnboardingProgress: vi.fn(),
  useMe: vi.fn(),
}));
const storage = vi.hoisted(() => ({
  getItem: vi.fn(),
  setItem: vi.fn(),
}));

vi.mock('@/lib/hooks/admin', () => ({ useSetupStatus: hooks.useSetupStatus }));
vi.mock('@/lib/hooks/auth', () => ({
  useOnboardingProgress: hooks.useOnboardingProgress,
  useMe: hooks.useMe,
}));
vi.mock('@/components/dashboard/connect-agent-modal', () => ({
  ConnectAgentModal: () => <div data-testid="connect-agent-modal" />,
}));
vi.stubGlobal('localStorage', storage);

import { WelcomeBanner } from './welcome-banner';

describe('WelcomeBanner', () => {
  beforeEach(() => {
    storage.getItem.mockReset();
    storage.setItem.mockReset();
    storage.getItem.mockReturnValue(null);
    hooks.useSetupStatus.mockReturnValue({
      data: {
        openai_valid: false,
        anthropic_valid: false,
      },
    });
    hooks.useMe.mockReturnValue({ data: { user: { is_admin: true } } });
    hooks.useOnboardingProgress.mockReturnValue({
      checklist: {
        connected_agent: false,
        added_source: false,
        tried_search: false,
      },
      markConnectedAgent: vi.fn(),
      markAddedSource: vi.fn(),
      markTriedSearch: vi.fn(),
    });
  });

  it('points new users at the connect flow instead of MCP setup', () => {
    render(<WelcomeBanner totalEntities={0} />);

    expect(screen.getByText('connect your tools')).toBeInTheDocument();
    expect(
      screen.getByText(/one line in your terminal, or hand it to your agent/i)
    ).toBeInTheDocument();
    expect(screen.queryByText(/mcp/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/api keys/i)).not.toBeInTheDocument();
  });

  it('asks for no model setup when the server says Bedrock covers every plane', () => {
    hooks.useSetupStatus.mockReturnValue({
      data: {
        openai_configured: false,
        anthropic_configured: false,
        gemini_configured: false,
        providers_configured: true,
        configured_providers: ['bedrock'],
      },
    });

    render(<WelcomeBanner totalEntities={0} />);

    expect(screen.getAllByRole('listitem')).toHaveLength(3);
    expect(screen.queryByText('set up AI models')).not.toBeInTheDocument();
  });

  it('asks an admin to set up models when no provider is ready', () => {
    render(<WelcomeBanner totalEntities={0} />);

    expect(screen.getByRole('link', { name: /set up AI models/ })).toHaveAttribute(
      'href',
      '/settings/admin/ai'
    );
  });

  it('never tells a member that models need setup', () => {
    hooks.useMe.mockReturnValue({ data: { user: { is_admin: false } } });

    render(<WelcomeBanner totalEntities={0} />);

    expect(screen.queryByText('set up AI models')).not.toBeInTheDocument();
  });

  it('shows no model status until the server has answered', () => {
    hooks.useSetupStatus.mockReturnValue({ data: undefined });

    render(<WelcomeBanner totalEntities={0} />);

    expect(screen.queryByText('set up AI models')).not.toBeInTheDocument();
  });

  it('counts what is left and leaves once everything is done', () => {
    const progress = (done: boolean) => ({
      checklist: { connected_agent: true, added_source: true, tried_search: done },
      markConnectedAgent: vi.fn(),
      markAddedSource: vi.fn(),
      markTriedSearch: vi.fn(),
    });
    hooks.useMe.mockReturnValue({ data: { user: { is_admin: false } } });
    hooks.useOnboardingProgress.mockReturnValue(progress(false));
    const { rerender } = render(<WelcomeBanner totalEntities={3} />);

    expect(screen.getByRole('heading', { name: 'one thing left to set up.' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /connect your tools, done/ })).toBeInTheDocument();

    hooks.useOnboardingProgress.mockReturnValue(progress(true));
    rerender(<WelcomeBanner totalEntities={3} />);
    expect(screen.queryByRole('heading')).not.toBeInTheDocument();
  });

  it('stays hidden after someone hides it', async () => {
    const onDismiss = vi.fn();
    const { user } = render(<WelcomeBanner totalEntities={3} onDismiss={onDismiss} />);

    await user.click(screen.getByRole('button', { name: 'hide this' }));

    expect(storage.setItem).toHaveBeenCalledWith('sibyl:welcome-banner-dismissed', 'true');
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(screen.queryByRole('heading')).not.toBeInTheDocument();
  });
});
