import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@/test/utils';
import ResetPasswordPage from './page';

let searchParams = new URLSearchParams({ token: 'reset-token' });

const apiMocks = vi.hoisted(() => ({
  confirmPasswordReset: vi.fn(),
}));

vi.mock('next/navigation', () => ({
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

vi.mock('@/lib/api', () => ({
  api: {
    security: {
      confirmPasswordReset: apiMocks.confirmPasswordReset,
    },
  },
}));

describe('ResetPasswordPage', () => {
  beforeEach(() => {
    searchParams = new URLSearchParams({ token: 'reset-token' });
    apiMocks.confirmPasswordReset.mockReset();
  });

  it('confirms a new password with the reset token', async () => {
    apiMocks.confirmPasswordReset.mockResolvedValue({ success: true });
    const { user } = render(<ResetPasswordPage />);

    const form = screen.getByRole('form', { name: 'Set new password' });
    await user.type(within(form).getByLabelText('new password'), 'new-password');
    await user.type(within(form).getByLabelText('once more'), 'new-password');
    await user.click(within(form).getByRole('button', { name: 'save password' }));

    expect(apiMocks.confirmPasswordReset).toHaveBeenCalledWith({
      token: 'reset-token',
      new_password: 'new-password',
    });
    expect(await screen.findByText('password saved.')).toBeInTheDocument();
  });

  it.each([
    [
      'account_busy',
      'Your account did not change. Try again.',
      'Your account did not change. Try again.',
    ],
    [
      'invalid_request',
      'This reset link has expired',
      'Could not update that password. Request a new reset link.',
    ],
  ])('says after %s what helps next', async (error, message, shown) => {
    apiMocks.confirmPasswordReset.mockRejectedValue(new Error(JSON.stringify({ error, message })));
    const { user } = render(<ResetPasswordPage />);

    await user.type(screen.getByLabelText('new password'), 'new-password');
    await user.type(screen.getByLabelText('once more'), 'new-password');
    await user.click(screen.getByRole('button', { name: 'save password' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(shown);
  });

  it('sends nothing when the two passwords differ', async () => {
    const { user } = render(<ResetPasswordPage />);

    await user.type(screen.getByLabelText('new password'), 'new-password');
    await user.type(screen.getByLabelText('once more'), 'other-password');
    await user.click(screen.getByRole('button', { name: 'save password' }));

    expect(screen.getByRole('alert')).toHaveTextContent('Passwords do not match.');
    expect(apiMocks.confirmPasswordReset).not.toHaveBeenCalled();
  });

  it('shows a recovery path when the reset token is missing', () => {
    searchParams = new URLSearchParams();

    render(<ResetPasswordPage />);

    expect(screen.getByText('that link is no good.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'back to sign-in' })).toHaveAttribute('href', '/login');
  });
});
