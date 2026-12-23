'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { EntryFrame } from '@/components/entry/entry-frame';
import { ENTRY_BUTTON, ENTRY_BUTTON_QUIET, EntryHeading } from '@/components/entry/entry-parts';

export default function NotFound() {
  const router = useRouter();
  return (
    <EntryFrame mark={false}>
      <EntryHeading lead="The link may be old, or it may belong to a team you're not in.">
        nothing here.
      </EntryHeading>
      <div className="flex max-w-md flex-col gap-1">
        <Link href="/" className={ENTRY_BUTTON}>
          go home
        </Link>
        <button type="button" onClick={() => router.back()} className={ENTRY_BUTTON_QUIET}>
          go back
        </button>
      </div>
    </EntryFrame>
  );
}
