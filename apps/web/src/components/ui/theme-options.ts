import { Computer, HalfMoon, SunLight } from 'iconoir-react';
import type { ThemePreference } from '@/lib/theme';

export const THEME_OPTIONS: {
  value: ThemePreference;
  icon: typeof HalfMoon;
  label: string;
  /** One word, where the options stand side by side. */
  short: string;
}[] = [
  { value: 'neon', icon: HalfMoon, label: 'Neon (Dark)', short: 'neon' },
  { value: 'dawn', icon: SunLight, label: 'Dawn (Light)', short: 'dawn' },
  { value: 'system', icon: Computer, label: 'System', short: 'system' },
];
