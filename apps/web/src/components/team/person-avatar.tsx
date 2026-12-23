'use client';

import { useState } from 'react';

const SIZES = {
  xs: 'w-5 text-[0.625rem]',
  sm: 'w-8 text-sm',
  md: 'w-12 text-lg',
} as const;

// A stable color per person, so the same teammate reads the same everywhere.
const TONES = [
  'bg-fill-violet',
  'bg-fill-cyan',
  'bg-fill-coral',
  'bg-fill-green',
  'bg-fill-amber',
] as const;

export function initialsFor(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return '?';
  const first = words[0].charAt(0);
  const last = words.length > 1 ? words[words.length - 1].charAt(0) : '';
  return `${first}${last}`.toUpperCase();
}

/** Which of the five person colors a seed gets, so other surfaces can match it. */
export function toneIndexFor(seed: string): number {
  let hash = 0;
  for (let index = 0; index < seed.length; index++) {
    hash = (hash * 31 + seed.charCodeAt(index)) | 0;
  }
  return Math.abs(hash) % TONES.length;
}

function toneFor(seed: string): string {
  return TONES[toneIndexFor(seed)];
}

interface PersonAvatarProps {
  name: string;
  /** Seeds the fallback color; the user id keeps it stable across renames. */
  seed?: string;
  avatarUrl?: string | null;
  size?: keyof typeof SIZES;
  /** Neutral and dimmed, for someone with nothing in the window. */
  muted?: boolean;
  className?: string;
}

/** Profile photo in a hexagon, or initials on the person's color when there is none. */
export function PersonAvatar({
  name,
  seed,
  avatarUrl,
  size = 'sm',
  muted = false,
  className = '',
}: PersonAvatarProps) {
  const [failed, setFailed] = useState(false);
  const base = `hex shrink-0 self-start ${SIZES[size]} ${className}`;

  if (avatarUrl && !failed) {
    return (
      <img
        src={avatarUrl}
        alt=""
        aria-hidden="true"
        onError={() => setFailed(true)}
        className={`${base} object-cover ${muted ? 'opacity-60 grayscale' : ''}`}
      />
    );
  }

  return (
    <span
      aria-hidden="true"
      className={`${base} inline-flex items-center justify-center font-bold ${
        muted ? 'bg-sc-bg-surface text-sc-fg-muted' : `${toneFor(seed ?? name)} text-fill-ink`
      }`}
    >
      {initialsFor(name)}
    </span>
  );
}
