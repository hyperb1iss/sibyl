'use client';

import { Toaster } from 'sonner';

import { useTheme } from '@/lib/theme';

export function ThemedToaster() {
  const { theme } = useTheme();

  return (
    <Toaster
      theme={theme === 'dawn' ? 'light' : 'dark'}
      position="bottom-right"
      toastOptions={{
        style: {
          background: 'var(--sc-bg-surface)',
          border: 0,
          borderRadius: 0,
          fontFamily: 'var(--font-sans)',
          fontSize: '1rem',
          color: 'var(--sc-fg-primary)',
        },
      }}
    />
  );
}
