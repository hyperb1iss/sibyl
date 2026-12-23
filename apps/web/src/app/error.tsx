'use client';

import { useEffect } from 'react';
import { EntryFrame } from '@/components/entry/entry-frame';
import { ENTRY_BUTTON, ENTRY_BUTTON_QUIET, EntryHeading } from '@/components/entry/entry-parts';
import { useTryAgain } from '@/lib/hooks/try-again';

/** For a crash on a page outside the main shell, such as signing in. */
export default function ErrorPage({ error, retry }: { error: unknown; retry: () => void }) {
  const { trying, tryAgain } = useTryAgain(retry);

  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <EntryFrame mark={false}>
      <EntryHeading lead="Something unexpected stopped this page. Try again, and check the server if it keeps happening.">
        that broke.
      </EntryHeading>
      <div className="flex max-w-md flex-col gap-1">
        <button type="button" disabled={trying} onClick={tryAgain} className={ENTRY_BUTTON}>
          try again
        </button>
        {/* A full load, so whatever broke starts over. */}
        <a href="/" className={ENTRY_BUTTON_QUIET}>
          go home
        </a>
      </div>
    </EntryFrame>
  );
}
