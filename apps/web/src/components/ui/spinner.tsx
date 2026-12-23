'use client';

import { useEffect, useState } from 'react';

export type SpinnerSize = 'xs' | 'sm' | 'md' | 'lg' | 'xl';

interface SpinnerProps {
  size?: SpinnerSize;
  color?: 'purple' | 'cyan' | 'white' | 'current';
  className?: string;
}

const sizes: Record<SpinnerSize, string> = {
  xs: 'size-3',
  sm: 'size-4',
  md: 'size-6',
  lg: 'size-10',
  xl: 'size-14',
};

const colors: Record<NonNullable<SpinnerProps['color']>, string> = {
  purple: 'text-sc-purple',
  cyan: 'text-sc-cyan',
  white: 'text-fill-paper',
  current: 'text-current',
};

const SIDES = [
  'M10 1 18 5.5',
  'M18 5.5 18 14.5',
  'M18 14.5 10 19',
  'M10 19 2 14.5',
  'M2 14.5 2 5.5',
  'M2 5.5 10 1',
];

/** A hexagon whose sides light up one after another. */
export function Spinner({ size = 'md', color = 'cyan', className = '' }: SpinnerProps) {
  return (
    <span
      className={`inline-block shrink-0 ${sizes[size]} ${colors[color]} ${className}`}
      role="status"
      aria-label="Loading"
    >
      <svg viewBox="0 0 20 20" className="block size-full" aria-hidden="true">
        {SIDES.map((side, index) => (
          <path
            key={side}
            d={side}
            fill="none"
            stroke="currentColor"
            strokeWidth="3"
            strokeLinecap="square"
            className="spinner-side"
            style={{ animationDelay: `${index * 0.15}s` }}
          />
        ))}
      </svg>
    </span>
  );
}

// Centered loading state for full sections with cycling messages
interface LoadingStateProps {
  size?: SpinnerSize;
  message?: string;
  playful?: boolean;
}

const PLAYFUL_MESSAGES = [
  'asking around',
  'checking what everyone knows',
  'following the links',
  'nearly there',
];

export function LoadingState({ size = 'lg', message, playful = false }: LoadingStateProps) {
  const [currentMessage, setCurrentMessage] = useState(
    message || (playful ? PLAYFUL_MESSAGES[0] : undefined)
  );
  const [messageIndex, setMessageIndex] = useState(0);

  useEffect(() => {
    if (!playful || message) return;

    const interval = setInterval(() => {
      setMessageIndex(prev => (prev + 1) % PLAYFUL_MESSAGES.length);
    }, 2500);

    return () => clearInterval(interval);
  }, [playful, message]);

  useEffect(() => {
    if (playful && !message) {
      setCurrentMessage(PLAYFUL_MESSAGES[messageIndex]);
    }
  }, [messageIndex, playful, message]);

  return (
    <div className="flex flex-col items-center justify-center py-12 animate-fade-in">
      <Spinner size={size} />
      {currentMessage && (
        <p className="mt-4 text-sc-fg-muted text-sm animate-fade-in">{currentMessage}</p>
      )}
    </div>
  );
}

// Skeleton loaders for content placeholders
interface SkeletonProps {
  className?: string;
}

export function Skeleton({ className = '' }: SkeletonProps) {
  return <div className={`animate-pulse bg-sc-bg-highlight ${className}`} />;
}

export function SkeletonCard() {
  return (
    <div className="bg-sc-bg-elevated p-6 space-y-4 animate-fade-in">
      <div className="flex items-center justify-between">
        <Skeleton className="h-5 w-24" />
        <Skeleton className="h-5 w-5 rounded-full" />
      </div>
      <Skeleton className="h-8 w-32" />
      <Skeleton className="h-4 w-20" />
    </div>
  );
}

export function SkeletonList({ count = 3 }: { count?: number }) {
  return (
    <div className="space-y-4">
      {Array.from({ length: count }).map((_, i) => (
        <div
          key={i}
          className="bg-sc-bg-elevated p-4 animate-fade-in"
          style={{ animationDelay: `${i * 0.1}s` }}
        >
          <div className="flex items-start gap-4">
            <Skeleton className="h-6 w-16 rounded" />
            <div className="flex-1 space-y-2">
              <Skeleton className="h-5 w-48" />
              <Skeleton className="h-4 w-full" />
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}

// Progress indicator
interface ProgressSpinnerProps {
  progress: number; // 0-100
  size?: SpinnerSize;
  showPercent?: boolean;
}

export function ProgressSpinner({
  progress,
  size = 'lg',
  showPercent = true,
}: ProgressSpinnerProps) {
  const sizeMap = {
    xs: { container: 'w-6 h-6', text: 'text-[0.5rem]', stroke: '2' },
    sm: { container: 'w-8 h-8', text: 'text-[0.5rem]', stroke: '3' },
    md: { container: 'w-12 h-12', text: 'text-[0.625rem]', stroke: '4' },
    lg: { container: 'w-16 h-16', text: 'text-xs', stroke: '4' },
    xl: { container: 'w-24 h-24', text: 'text-sm', stroke: '5' },
  };

  const { container, text, stroke } = sizeMap[size];
  const radius = 20;
  const circumference = 2 * Math.PI * radius;
  const offset = circumference - (progress / 100) * circumference;

  return (
    <div className={`relative ${container}`}>
      <svg
        className="transform -rotate-90 w-full h-full"
        role="img"
        aria-label={`Loading: ${progress}%`}
      >
        <circle
          cx="50%"
          cy="50%"
          r={radius}
          stroke="currentColor"
          strokeWidth={stroke}
          fill="none"
          className="text-sc-bg-highlight"
        />
        <circle
          cx="50%"
          cy="50%"
          r={radius}
          stroke="currentColor"
          strokeWidth={stroke}
          fill="none"
          strokeDasharray={circumference}
          strokeDashoffset={offset}
          strokeLinecap="round"
          className="text-sc-cyan transition-all duration-300"
        />
      </svg>
      {showPercent && (
        <div
          className={`absolute inset-0 flex items-center justify-center ${text} font-bold text-sc-fg-primary`}
        >
          {Math.round(progress)}%
        </div>
      )}
    </div>
  );
}
