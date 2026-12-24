import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@/test/utils';

const hooks = vi.hoisted(() => ({
  useAdminAudit: vi.fn(),
  useMe: vi.fn(),
  useOrgMembers: vi.fn(),
}));

const apiExport = vi.hoisted(() => vi.fn());

vi.mock('@/lib/hooks', () => hooks);
vi.mock('@/lib/api', async importOriginal => {
  const actual = await importOriginal<typeof import('@/lib/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      admin: {
        ...actual.api.admin,
        audit: {
          ...actual.api.admin.audit,
          export: apiExport,
        },
      },
    },
  };
});

import AdminAuditPage from './page';

describe('AdminAuditPage', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  beforeEach(() => {
    apiExport.mockReset();
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:audit');
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined);
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
    hooks.useMe.mockReturnValue({ data: { organization: { id: 'org-1', slug: 'acme' } } });
    hooks.useOrgMembers.mockReturnValue({
      data: {
        members: [
          { user: { id: 'user-1', name: 'Ada', email: 'ada@acme.example', avatar_url: null } },
          { user: { id: 'user-2', name: 'Grace', email: 'grace@acme.example', avatar_url: null } },
        ],
      },
    });
    hooks.useAdminAudit.mockReturnValue({
      data: {
        total: 1,
        limit: 50,
        offset: 0,
        has_more: false,
        events: [
          {
            id: 'audit-1',
            organization_id: 'org-1',
            user_id: 'user-1',
            action: 'auth.api_key.create',
            resource: 'api_key:abc',
            ip_address: '127.0.0.1',
            user_agent: 'pytest',
            details: { scope: 'api:read' },
            created_at: '2026-05-22T09:30:00Z',
          },
        ],
      },
      isLoading: false,
      isFetching: false,
      error: null,
      refetch: vi.fn(),
    });
    apiExport.mockResolvedValue(new Blob(['audit'], { type: 'application/json' }));
  });

  const pick = async (user: ReturnType<typeof render>['user'], label: string, option: string) => {
    await user.click(screen.getByRole('combobox', { name: label }));
    await user.click(
      within(await screen.findByRole('listbox')).getByRole('option', { name: option })
    );
  };

  it('says who did what, and keeps the exact record one press away', async () => {
    const { user } = render(<AdminAuditPage />);

    expect(screen.getByRole('heading', { level: 1, name: 'audit log' })).toBeInTheDocument();
    expect(screen.queryByText('api_key:abc')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /Ada created an API key/ }));

    expect(screen.getByText('auth.api_key.create')).toBeInTheDocument();
    expect(screen.getByText('user-1')).toBeInTheDocument();
    expect(screen.getByText('api_key:abc')).toBeInTheDocument();
    expect(screen.getByText('127.0.0.1')).toBeInTheDocument();
    expect(screen.getByText(/"scope": "api:read"/)).toBeInTheDocument();
  });

  it('passes the active filters to JSON export', async () => {
    const { user } = render(<AdminAuditPage />);

    await pick(user, 'Action', 'searched memory');
    await pick(user, 'Person', 'Grace');
    await user.click(screen.getByRole('button', { name: 'more filters' }));
    await user.type(screen.getByLabelText('done to'), 'project:alpha');
    await user.click(screen.getByRole('button', { name: 'download JSON' }));

    expect(apiExport).toHaveBeenCalledWith(
      expect.objectContaining({
        action: 'memory.recall',
        user_id: 'user-2',
        resource: 'project:alpha',
        limit: 5000,
        offset: undefined,
        format: 'json',
      })
    );
  });

  it('finds someone who left and an action the menu does not list', async () => {
    const { user } = render(<AdminAuditPage />);

    await user.click(screen.getByRole('button', { name: 'more filters' }));
    await user.type(screen.getByLabelText('person ID'), 'user-9');
    expect(hooks.useAdminAudit).toHaveBeenLastCalledWith(
      expect.objectContaining({ user_id: undefined })
    );
    await user.type(screen.getByLabelText('action name'), 'memory.new_thing{Enter}');

    expect(hooks.useAdminAudit).toHaveBeenLastCalledWith(
      expect.objectContaining({ user_id: 'user-9', action: 'memory.new_thing' })
    );
    expect(screen.getByRole('combobox', { name: 'Person' })).toHaveTextContent('someone (user-9)');
    expect(screen.getByRole('combobox', { name: 'Action' })).toHaveTextContent(
      'ran memory new thing'
    );
  });

  it('goes back to the newest events when a filter changes', async () => {
    const page = hooks.useAdminAudit();
    hooks.useAdminAudit.mockReturnValue({
      ...page,
      data: { ...page.data, total: 120, has_more: true },
    });
    const { user } = render(<AdminAuditPage />);

    await user.click(screen.getByRole('button', { name: 'older' }));
    expect(hooks.useAdminAudit).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 50 }));

    await pick(user, 'Person', 'Grace');
    expect(hooks.useAdminAudit).toHaveBeenLastCalledWith(
      expect.objectContaining({ offset: 0, user_id: 'user-2' })
    );
  });
});
