'use client';

import type { TeamActivityWindow } from '@/lib/api/activity';
import { TEAM_ACTIVITY_WINDOW_CONFIG, TEAM_ACTIVITY_WINDOWS } from '@/lib/constants/activity';

interface WindowSwitcherProps {
  value: TeamActivityWindow;
  onChange: (value: TeamActivityWindow) => void;
}

/** How far back the page looks: 24 hours, 7 days or 30. */
export function WindowSwitcher({ value, onChange }: WindowSwitcherProps) {
  return (
    <div role="group" aria-label="Time window" className="flex flex-wrap gap-1">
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
            className={`min-h-11 px-4.5 font-semibold font-wide whitespace-nowrap transition-colors duration-100 ${
              active
                ? 'bg-fill-magenta text-fill-ink'
                : 'bg-sc-bg-elevated text-sc-fg-muted hover:bg-sc-bg-surface hover:text-sc-fg-primary'
            }`}
          >
            {TEAM_ACTIVITY_WINDOW_CONFIG[option].label}
          </button>
        );
      })}
    </div>
  );
}
