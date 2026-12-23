'use client';

import { SettingsPageHeader } from '@/components/settings/primitives';
import { type ThemePreference, useTheme } from '@/lib/theme';

const THEMES: { preference: ThemePreference; label: string }[] = [
  { preference: 'neon', label: 'neon' },
  { preference: 'dawn', label: 'dawn' },
  { preference: 'system', label: 'match my computer' },
];

/** The page in miniature: page, a row, and a selected row, in that theme's own colors. */
function ThemeSample({ theme }: { theme: 'neon' | 'dawn' }) {
  return (
    <span data-theme={theme} className="flex flex-1 flex-col justify-end gap-1 bg-sc-bg-dark p-4">
      <span className="mb-1 text-3xl leading-none font-extrabold font-widest text-sc-fg-primary">
        aa
      </span>
      <span className="h-4 w-full bg-fill-cyan" />
      <span className="h-4 w-full bg-sc-bg-elevated" />
      <span className="h-4 w-2/3 bg-sc-bg-surface" />
    </span>
  );
}

export default function ThemePage() {
  const { preference, setPreference } = useTheme();

  return (
    <>
      <SettingsPageHeader title="theme" />
      <fieldset className="grid grid-cols-2 gap-1 sm:grid-cols-3">
        <legend className="sr-only">Theme</legend>
        {THEMES.map(theme => {
          const selected = theme.preference === preference;
          return (
            <label
              key={theme.preference}
              className={`flex cursor-pointer flex-col max-sm:last:col-span-2 outline-sc-cyan transition-colors duration-100 has-focus-visible:outline-3 has-focus-visible:outline-offset-2 ${
                selected
                  ? 'bg-fill-magenta text-fill-ink'
                  : 'bg-sc-bg-elevated hover:bg-sc-bg-surface'
              }`}
            >
              <input
                type="radio"
                name="theme"
                value={theme.preference}
                checked={selected}
                onChange={() => setPreference(theme.preference)}
                className="sr-only"
              />
              <span aria-hidden="true" className="m-1 mb-0 flex h-44">
                {theme.preference !== 'dawn' && <ThemeSample theme="neon" />}
                {theme.preference !== 'neon' && <ThemeSample theme="dawn" />}
              </span>
              <span className="px-4.5 py-3.5 text-xl font-semibold font-wide">{theme.label}</span>
            </label>
          );
        })}
      </fieldset>
    </>
  );
}
