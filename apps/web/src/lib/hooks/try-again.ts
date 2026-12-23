import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

/**
 * Trying a crashed page again. What it had loaded may be what broke it, so
 * that is forgotten and loaded fresh, not drawn from the cache a second time.
 */
export function useTryAgain(retry: () => void) {
  const queryClient = useQueryClient();
  const [trying, setTrying] = useState(false);

  const tryAgain = async () => {
    setTrying(true);
    queryClient.removeQueries({ type: 'inactive' });
    // The shell around the page still shows these, so they are kept until new ones arrive.
    await queryClient.refetchQueries({ type: 'active' });
    setTrying(false);
    retry();
  };

  return { trying, tryAgain };
}
