'use client';

import { ArrowRight, Check, Command, Plus, Zap } from 'lucide-react';

interface CompletionStepProps {
  onFinish: () => void;
}

export function CompletionStep({ onFinish }: CompletionStepProps) {
  return (
    <div className="p-5">
      {/* Celebration */}
      <div className="text-center">
        {/* Animated glow effect */}
        <div className="relative inline-flex items-center justify-center mb-5">
          <div className="absolute w-20 h-20 rounded-full bg-sc-bg-highlight animate-pulse" />
          <div className="absolute w-16 h-16 rounded-full bg-sc-bg-highlight animate-pulse delay-75" />
          <div className="relative inline-flex items-center justify-center w-14 h-14 rounded-full bg-fill-violet text-fill-ink text-sc-bg-dark">
            <Check className="w-7 h-7" />
          </div>
        </div>

        <h2 className="text-xl font-semibold text-sc-fg-primary mb-2">You're All Set!</h2>
        <p className="text-sc-fg-muted text-sm mb-6 max-w-sm mx-auto">
          Your knowledge graph is ready. Start capturing patterns, tracking tasks, and building your
          team's wisdom.
        </p>

        {/* Quick tips */}
        <div className="bg-sc-bg-dark rounded-xl p-4 mb-6 text-left">
          <h3 className="font-medium text-sc-fg-primary mb-3 text-sm">Quick Tips</h3>
          <ul className="space-y-2.5 text-sm text-sc-fg-muted">
            <li className="flex items-start gap-2.5">
              <span className="flex items-center justify-center w-5 h-5 rounded bg-fill-magenta text-fill-ink shrink-0 mt-0.5">
                <Command className="w-3 h-3" />
              </span>
              <span>
                Press{' '}
                <kbd className="px-1.5 py-0.5 text-xs bg-sc-bg-elevated rounded font-mono">⌘K</kbd>{' '}
                to quickly search your knowledge
              </span>
            </li>
            <li className="flex items-start gap-2.5">
              <span className="w-5 h-5 rounded bg-fill-cyan text-fill-ink flex items-center justify-center shrink-0 mt-0.5">
                <Plus className="w-3 h-3" />
              </span>
              <span>Add learnings after completing tasks to build memory</span>
            </li>
            <li className="flex items-start gap-2.5">
              <span className="w-5 h-5 rounded bg-fill-green text-fill-ink flex items-center justify-center shrink-0 mt-0.5">
                <Zap className="w-3 h-3" />
              </span>
              <span>Connect another machine any time with sibyl setup</span>
            </li>
          </ul>
        </div>

        <button
          type="button"
          onClick={onFinish}
          className="flex items-center justify-center gap-2 w-full px-5 py-3 bg-fill-magenta hover:bg-fill-magenta-bright text-fill-ink rounded-lg font-medium transition-colors duration-200"
        >
          Go to Dashboard
          <ArrowRight className="w-4 h-4" />
        </button>
      </div>
    </div>
  );
}
