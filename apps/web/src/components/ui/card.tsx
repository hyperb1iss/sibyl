'use client';

import type { HTMLAttributes, ReactNode } from 'react';

type CardVariant =
  'default' | 'elevated' | 'interactive' | 'bordered' | 'error' | 'warning' | 'success';

interface CardProps extends HTMLAttributes<HTMLDivElement> {
  variant?: CardVariant;
  children: ReactNode;
}

// Flat panels. Status variants are solid color, so they read from across the room.
const variants: Record<CardVariant, string> = {
  default: 'bg-sc-bg-elevated',
  elevated: 'bg-sc-bg-highlight',
  interactive:
    'bg-sc-bg-elevated cursor-pointer transition-colors duration-100 hover:bg-sc-bg-surface',
  bordered: 'border-2 border-sc-bg-surface',
  error: 'bg-fill-red text-fill-ink',
  warning: 'bg-fill-yellow text-fill-ink',
  success: 'bg-fill-green text-fill-ink',
};

export function Card({ variant = 'default', children, className = '', ...props }: CardProps) {
  return (
    <div className={`p-5 sm:p-6 ${variants[variant]} ${className}`} {...props}>
      {children}
    </div>
  );
}
