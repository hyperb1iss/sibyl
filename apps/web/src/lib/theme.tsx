'use client';

import { type ReactNode, useEffect, useSyncExternalStore } from 'react';
import { isModifierChord } from '@/lib/keyboard';

export type Theme = 'neon' | 'dawn';
export type ThemePreference = Theme | 'system';

const STORAGE_KEY = 'sibyl-theme';
const LIGHT_QUERY = '(prefers-color-scheme: light)';

const listeners = new Set<() => void>();

function notify() {
  for (const listener of listeners) listener();
}

/** Hears a change made here, in another tab, or by the operating system. */
function subscribe(callback: () => void) {
  const onStorage = (event: StorageEvent) => {
    if (event.key === STORAGE_KEY) callback();
  };
  const media = window.matchMedia(LIGHT_QUERY);
  listeners.add(callback);
  window.addEventListener('storage', onStorage);
  media.addEventListener('change', callback);
  return () => {
    listeners.delete(callback);
    window.removeEventListener('storage', onStorage);
    media.removeEventListener('change', callback);
  };
}

function readPreference(): ThemePreference {
  // Guard against environments without Web Storage (hardened test envs).
  if (typeof localStorage === 'undefined') return 'system';
  const stored = localStorage.getItem(STORAGE_KEY);
  return stored === 'neon' || stored === 'dawn' ? stored : 'system';
}

function readTheme(): Theme {
  const preference = readPreference();
  if (preference !== 'system') return preference;
  return window.matchMedia(LIGHT_QUERY).matches ? 'dawn' : 'neon';
}

function setPreference(preference: ThemePreference) {
  if (typeof localStorage !== 'undefined') localStorage.setItem(STORAGE_KEY, preference);
  notify();
}

/** Cycles neon, dawn, system. */
function toggleTheme() {
  const current = readPreference();
  setPreference(current === 'neon' ? 'dawn' : current === 'dawn' ? 'system' : 'neon');
}

/**
 * The saved preference and the theme it resolves to.
 *
 * Every caller reads the store itself instead of taking the value from a
 * context. React hydrates Suspense boundaries one at a time, and a provider
 * above them switches to the browser's value as soon as it has hydrated, so a
 * boundary hydrating later would render the saved theme over server markup
 * made without it. A store read inside the boundary starts from the server's
 * value every time.
 */
export function useTheme() {
  const preference = useSyncExternalStore<ThemePreference>(
    subscribe,
    readPreference,
    () => 'system'
  );
  const theme = useSyncExternalStore<Theme>(subscribe, readTheme, () => 'neon');
  return { theme, preference, setPreference, toggleTheme };
}

/** Cmd/Ctrl + Shift + L cycles the theme, wherever the focus is. */
export function useThemeShortcut() {
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (isModifierChord(event) && event.shiftKey && event.key.toLowerCase() === 'l') {
        event.preventDefault();
        toggleTheme();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, []);
}

/** Keeps `data-theme` on the document in step with the preference. */
export function ThemeProvider({ children }: { children: ReactNode }) {
  const { theme } = useTheme();

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
  }, [theme]);

  return children;
}
