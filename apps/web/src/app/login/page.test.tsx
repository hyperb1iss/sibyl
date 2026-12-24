import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useAuthProviders, useSetupStatus } from '@/lib/hooks';
import { render, screen, within } from '@/test/utils';
import LoginPage from './page';

const routerReplace = vi.fn();
let searchParams = new URLSearchParams();

const apiMocks = vi.hoisted(() => ({
  requestPasswordReset: vi.fn(),
}));

vi.mock('next/navigation', () => ({
  useRouter: () => ({
    replace: routerReplace,
    push: vi.fn(),
    prefetch: vi.fn(),
    back: vi.fn(),
    forward: vi.fn(),
    refresh: vi.fn(),
  }),
  useSearchParams: () => searchParams,
}));

vi.mock('next/image', () => ({
  default: ({
    priority,
    ...props
  }: React.ImgHTMLAttributes<HTMLImageElement> & { priority?: boolean }) => {
    void priority;
    const { alt = '', ...imageProps } = props;
    return <img alt={alt} {...imageProps} />;
  },
}));

vi.mock('@/lib/hooks', () => ({
  useAuthProviders: vi.fn(),
  useSetupStatus: vi.fn(),
}));

vi.mock('@/lib/api', () => ({
  api: {
    security: {
      requestPasswordReset: apiMocks.requestPasswordReset,
    },
  },
}));

const setupStatus = {
  needs_setup: false,
  sso_first_run: false,
  has_users: true,
  has_orgs: true,
  setup_complete: true,
  public_signups_enabled: false,
  openai_configured: false,
  anthropic_configured: false,
  gemini_configured: false,
  openai_valid: null,
  anthropic_valid: null,
  gemini_valid: null,
};

function authProvidersResult(data: ReturnType<typeof useAuthProviders>['data']) {
  return { data, isLoading: false } as unknown as ReturnType<typeof useAuthProviders>;
}

describe('LoginPage', () => {
  afterEach(() => vi.unstubAllGlobals());

  beforeEach(() => {
    routerReplace.mockClear();
    apiMocks.requestPasswordReset.mockReset();
    searchParams = new URLSearchParams();
    vi.mocked(useSetupStatus).mockReturnValue({
      data: setupStatus,
      isLoading: false,
    } as ReturnType<typeof useSetupStatus>);
    vi.mocked(useAuthProviders).mockReturnValue(
      authProvidersResult({ local_auth_enabled: true, break_glass_enabled: false, providers: [] })
    );
  });

  it('hides account creation when public signups are disabled', () => {
    render(<LoginPage />);

    expect(screen.getByRole('button', { name: 'sign in' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /create an? ?account/ })).not.toBeInTheDocument();
  });

  it('shows account creation when public signups are enabled', async () => {
    vi.mocked(useSetupStatus).mockReturnValue({
      data: { ...setupStatus, public_signups_enabled: true },
      isLoading: false,
    } as ReturnType<typeof useSetupStatus>);

    const { container, user } = render(<LoginPage />);
    await user.type(screen.getByLabelText('email'), 'alice@example.com');
    await user.click(screen.getByRole('button', { name: 'create an account' }));

    expect(screen.getByRole('button', { name: 'create account' })).toBeInTheDocument();
    expect(container.querySelector('form[action="/api/auth/local/signup"]')).toBeInTheDocument();
    expect(screen.getByLabelText('email')).toHaveValue('alice@example.com');
  });

  it('shows account creation for invitation links', async () => {
    searchParams = new URLSearchParams({ invite: 'invite-token' });
    const { container, user } = render(<LoginPage />);

    expect(screen.getByRole('button', { name: 'create account' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: "you're invited." })).toBeInTheDocument();
    expect(
      container.querySelector('form[action="/api/auth/local/signup"] input[name="invite_token"]')
    ).toHaveAttribute('value', 'invite-token');

    await user.click(screen.getByRole('button', { name: 'I have an account' }));

    expect(screen.getByRole('heading', { name: 'sign in.' })).toBeInTheDocument();
    expect(
      container.querySelector('form[action="/api/auth/local/login"] input[name="invite_token"]')
    ).toHaveAttribute('value', 'invite-token');
  });

  it('hides local forms when local auth is disabled', () => {
    vi.mocked(useAuthProviders).mockReturnValue(
      authProvidersResult({
        local_auth_enabled: false,
        break_glass_enabled: false,
        providers: [{ name: 'entra', label: 'Entra', login_url: '/api/auth/oidc/entra/login' }],
      })
    );

    const { container } = render(<LoginPage />);

    expect(screen.getByRole('link', { name: 'continue with Entra' })).toHaveAttribute(
      'href',
      '/api/auth/oidc/entra/login'
    );
    expect(container.querySelector('form[action="/api/auth/local/login"]')).not.toBeInTheDocument();
    expect(
      container.querySelector('form[action="/api/auth/local/signup"]')
    ).not.toBeInTheDocument();
  });

  it('sends the first person to setup, which makes the first account', () => {
    vi.mocked(useSetupStatus).mockReturnValue({
      data: { ...setupStatus, needs_setup: true },
      isLoading: false,
    } as ReturnType<typeof useSetupStatus>);

    render(<LoginPage />);

    expect(routerReplace).toHaveBeenCalledWith('/setup');
    expect(screen.getByRole('status', { name: 'Opening setup' })).toBeInTheDocument();
  });

  it('lets the first person sign in through the company provider instead of setup', () => {
    vi.mocked(useSetupStatus).mockReturnValue({
      data: { ...setupStatus, needs_setup: true, sso_first_run: true },
      isLoading: false,
    } as ReturnType<typeof useSetupStatus>);
    // Like the real hook, it has nothing to show unless the page asks.
    vi.mocked(useAuthProviders).mockImplementation(options =>
      authProvidersResult(
        options?.enabled === false
          ? undefined
          : {
              local_auth_enabled: false,
              break_glass_enabled: false,
              providers: [
                { name: 'entra', label: 'Entra', login_url: '/api/auth/oidc/entra/login' },
              ],
            }
      )
    );

    render(<LoginPage />);

    expect(screen.getByRole('link', { name: 'continue with Entra' })).toBeInTheDocument();
    expect(routerReplace).not.toHaveBeenCalled();
  });

  it('offers another try, not a password form, when the ways to sign in did not load', async () => {
    const reload = vi.fn();
    vi.stubGlobal('location', { ...window.location, reload });
    vi.mocked(useAuthProviders).mockReturnValue(authProvidersResult(undefined));

    const { container, user } = render(<LoginPage />);

    expect(screen.getByRole('heading', { name: "the server isn't answering." })).toHaveFocus();
    expect(container.querySelector('form')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'try again' }));
    expect(reload).toHaveBeenCalledOnce();
  });

  it('preserves safe next redirects on OIDC links', () => {
    searchParams = new URLSearchParams({ next: '/studio' });
    vi.mocked(useAuthProviders).mockReturnValue(
      authProvidersResult({
        local_auth_enabled: false,
        break_glass_enabled: false,
        providers: [{ name: 'entra', label: 'Entra', login_url: '/api/auth/oidc/entra/login' }],
      })
    );

    render(<LoginPage />);

    expect(screen.getByRole('link', { name: 'continue with Entra' })).toHaveAttribute(
      'href',
      '/api/auth/oidc/entra/login?redirect=%2Fstudio'
    );
  });

  it('shows an incident reason field for break-glass login', () => {
    vi.mocked(useAuthProviders).mockReturnValue(
      authProvidersResult({
        local_auth_enabled: true,
        break_glass_enabled: true,
        providers: [],
      })
    );

    render(<LoginPage />);

    expect(screen.getByLabelText('incident reason')).toHaveAttribute('name', 'break_glass_reason');
  });

  it.each([
    ['break_glass_expired', 'Break-glass access has ended.'],
    ['break_glass_ip_denied', 'Break-glass access is not open to your address.'],
  ])('says why break-glass login was refused for %s', (error, message) => {
    searchParams = new URLSearchParams({ error });
    render(<LoginPage />);

    expect(screen.getByRole('alert')).toHaveTextContent(message);
  });

  it('says what went wrong and never what the server sent', () => {
    searchParams = new URLSearchParams({ error: 'invalid_credentials' });
    const { unmount } = render(<LoginPage />);
    expect(screen.getByRole('alert')).toHaveTextContent('Invalid email or password.');
    unmount();

    searchParams = new URLSearchParams({ error: '<b>unknown</b>' });
    render(<LoginPage />);
    expect(screen.getByRole('alert')).toHaveTextContent('Something went wrong. Please try again.');
  });

  it.each(['__proto__', 'constructor', 'toString'])(
    'has a general message for %s, a name every object answers to',
    error => {
      searchParams = new URLSearchParams({ error });
      render(<LoginPage />);

      expect(screen.getByRole('alert')).toHaveTextContent(
        'Something went wrong. Please try again.'
      );
    }
  );

  it('tells someone the company provider let through what they still need', () => {
    searchParams = new URLSearchParams({ error: 'oidc_missing_role' });
    render(<LoginPage />);

    expect(screen.getByRole('alert')).toHaveTextContent('Ask whoever runs this server');
  });

  it('sends people to a page on this site only', () => {
    searchParams = new URLSearchParams({ next: '//evil.example' });
    const { container } = render(<LoginPage />);

    expect(container.querySelector('input[name="redirect"]')).toHaveAttribute('value', '/');
  });

  it('requests a password reset from the forgot-password flow', async () => {
    apiMocks.requestPasswordReset.mockResolvedValue({
      message: 'If an account exists, a reset email has been sent.',
    });
    const { user } = render(<LoginPage />);

    await user.click(screen.getByRole('button', { name: 'forgot your password?' }));

    const resetForm = screen.getByRole('form', { name: 'Reset password' });
    await user.type(within(resetForm).getByLabelText('email'), 'alice@example.com');
    await user.click(within(resetForm).getByRole('button', { name: 'send the link' }));

    expect(apiMocks.requestPasswordReset).toHaveBeenCalledWith({
      email: 'alice@example.com',
    });
    expect(
      await screen.findByText('If an account exists, a reset email has been sent.')
    ).toBeInTheDocument();
  });
});
