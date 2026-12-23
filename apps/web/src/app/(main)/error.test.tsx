import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import MainErrorPage from './error';

function Menu({ load }: { load: () => Promise<string> }) {
  const { data } = useQuery({ queryKey: ['menu'], queryFn: load });
  return <nav>{data}</nav>;
}

function renderCrash(client: QueryClient, retry: () => void, load = async () => 'menu') {
  return render(
    <QueryClientProvider client={client}>
      <Menu load={load} />
      <MainErrorPage error={new Error('boom')} retry={retry} />
    </QueryClientProvider>
  );
}

describe('a page that crashed', () => {
  afterEach(() => vi.restoreAllMocks());

  it('forgets what the page had loaded before trying again', async () => {
    vi.spyOn(console, 'error').mockReturnValue(undefined);
    const client = new QueryClient();
    client.setQueryData(['projects'], { entities: [null] });
    const seen: unknown[] = [];
    renderCrash(client, () => seen.push(client.getQueryData(['projects'])));

    fireEvent.click(screen.getByRole('button', { name: 'try again' }));

    await waitFor(() => expect(seen).toEqual([undefined]));
  });

  it('loads what the menu shares with the page again, without blanking it', async () => {
    vi.spyOn(console, 'error').mockReturnValue(undefined);
    const load = vi.fn().mockResolvedValueOnce('broken').mockResolvedValue('fixed');
    const retry = vi.fn();
    renderCrash(new QueryClient(), retry, load);
    await screen.findByText('broken');

    fireEvent.click(screen.getByRole('button', { name: 'try again' }));

    expect(screen.getByText('broken')).toBeInTheDocument();
    await screen.findByText('fixed');
    await waitFor(() => expect(retry).toHaveBeenCalledOnce());
  });
});
