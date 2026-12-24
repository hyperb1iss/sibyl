import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useSetupStatus } from '@/lib/hooks';
import { render, screen } from '@/test/utils';
import SetupPage from './page';

const routerReplace = vi.fn();

vi.mock('next/navigation', () => ({ useRouter: () => ({ replace: routerReplace }) }));
vi.mock('@/lib/hooks', () => ({ useSetupStatus: vi.fn() }));
vi.mock('@/components/setup', () => ({ SetupWizard: () => <p>the wizard</p> }));

function serverSays(status: { needs_setup: boolean; sso_first_run: boolean }) {
  vi.mocked(useSetupStatus).mockReturnValue({
    data: status,
    isLoading: false,
    error: null,
  } as ReturnType<typeof useSetupStatus>);
}

describe('SetupPage', () => {
  beforeEach(() => routerReplace.mockClear());

  it('opens the wizard on a fresh server', () => {
    serverSays({ needs_setup: true, sso_first_run: false });
    render(<SetupPage />);

    expect(screen.getByText('the wizard')).toBeInTheDocument();
    expect(routerReplace).not.toHaveBeenCalled();
  });

  it('sends people to sign in when the first sign-in is the setup', () => {
    serverSays({ needs_setup: true, sso_first_run: true });
    render(<SetupPage />);

    expect(routerReplace).toHaveBeenCalledWith('/login');
    expect(screen.queryByText('the wizard')).not.toBeInTheDocument();
  });

  it('goes home once setup is done', () => {
    serverSays({ needs_setup: false, sso_first_run: false });
    render(<SetupPage />);

    expect(routerReplace).toHaveBeenCalledWith('/');
  });
});
