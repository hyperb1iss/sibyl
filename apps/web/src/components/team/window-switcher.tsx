'use client';

import type { TeamActivityWindow } from '@/lib/api/activity';
import { TEAM_ACTIVITY_WINDOW_CONFIG, TEAM_ACTIVITY_WINDOWS } from '@/lib/constants/activity';

interface WindowSwitcherProps {
  value: TeamActivityWindow;
  onChange: (value: TeamActivityWindow) => void;
}

/** Segmented 24h / 7 days / 30 days control. */
export function WindowSwitcher({ value, onChange }: WindowSwitcherProps) {
  return (
    <div
      role="group"
      aria-label="Time window"
      className="flex items-center rounded-lg bg-sc-bg-base p-1 xs:inline-flex"
    >
      {TEAM_ACTIVITY_WINDOWS.map(option => {
        const active = option === value;
        return (
          <button
            key={option}
            type="button"
            aria-pressed={active}
            onClick={() => {
              if (!active) onChange(option);
            }}
            className={`flex h-8 flex-1 items-center justify-center rounded-lg px-3 xs:flex-none text-xs font-medium whitespace-nowrap transition-colors ${
              active
                ? 'bg-fill-magenta text-fill-ink'
                : 'text-sc-fg-muted hover:bg-sc-bg-surface hover:text-sc-fg-primary'
            }`}
          >
            {TEAM_ACTIVITY_WINDOW_CONFIG[option].label}
          </button>
        );
      })}
    </div>
  );
}
