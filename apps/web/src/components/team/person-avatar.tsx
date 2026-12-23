'use client';

import { useState } from 'react';

const SIZES = {
  xs: 'w-5 text-[0.625rem]',
  sm: 'w-8 text-sm',
  md: 'w-12 text-lg',
  lg: 'w-20 text-3xl font-extrabold font-widest @md:w-30 @md:text-5xl',
} as const;

// A stable color per person, so the same teammate reads the same everywhere.
const TONES = [
  'bg-fill-violet',
  'bg-fill-cyan',
  'bg-fill-coral',
  'bg-fill-green',
  'bg-fill-amber',
] as const;

function initialsFor(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return '?';
  const first = words[0].charAt(0);
  const last = words.length > 1 ? words[words.length - 1].charAt(0) : '';
  return `${first}${last}`.toUpperCase();
}

/** The solid block color a person gets, the same everywhere. Text on it is `text-fill-ink`. */
export function personFill(seed: string): string {
  let hash = 0;
  for (let index = 0; index < seed.length; index++) {
    hash = (hash * 31 + seed.charCodeAt(index)) | 0;
  }
  return TONES[Math.abs(hash) % TONES.length];
}

interface PersonAvatarProps {
  name: string;
  /** Seeds the fallback color; the user id keeps it stable across renames. */
  seed?: string;
  avatarUrl?: string | null;
  size?: keyof typeof SIZES;
  /** Neutral and dimmed, for someone with nothing in the window. */
  muted?: boolean;
  /** Sitting on a solid block, so the initials turn dark to stand out. */
  onFill?: boolean;
  className?: string;
}

/** Profile photo in a hexagon, or initials on the person's color when there is none. */
export function PersonAvatar({
  name,
  seed,
  avatarUrl,
  size = 'sm',
  muted = false,
  onFill = false,
  className = '',
}: PersonAvatarProps) {
  const [failed, setFailed] = useState(false);
  const base = `hex shrink-0 self-start ${SIZES[size]} ${className}`;
  const colors = onFill
    ? 'bg-fill-ink text-fill-paper'
    : muted
      ? 'bg-sc-bg-surface text-sc-fg-muted'
      : `${personFill(seed ?? name)} text-fill-ink`;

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
      className={`${base} inline-flex items-center justify-center font-bold ${colors}`}
    >
      {initialsFor(name)}
    </span>
  );
}
