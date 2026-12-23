'use client';

import { useEffect } from 'react';
import { Button } from '@/components/ui/button';
import { useTryAgain } from '@/lib/hooks/try-again';

/** For a page that crashed. The menu around it keeps working. */
export default function MainErrorPage({ error, retry }: { error: unknown; retry: () => void }) {
  const { trying, tryAgain } = useTryAgain(retry);

  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <div role="alert" className="animate-fade-in pt-6 pb-16">
      <h1 className="text-display">that broke.</h1>
      <p className="mt-6 max-w-xl text-xl text-sc-fg-muted">
        Something unexpected stopped this page. Try again, and check the server if it keeps
        happening.
      </p>
      <div className="mt-8 flex flex-wrap gap-1">
        <Button size="lg" loading={trying} onClick={tryAgain}>
          try again
        </Button>
        {/* A full load, so whatever broke starts over. */}
        <Button size="lg" variant="secondary" onClick={() => window.location.assign('/')}>
          go home
        </Button>
      </div>
    </div>
  );
}
