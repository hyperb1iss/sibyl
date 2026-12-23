'use client';

import { useRef, useState } from 'react';
import { Check, Copy } from '@/components/ui/icons';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import type { ConnectOs } from '@/lib/api/admin';
import { useConnectInfo } from '@/lib/hooks/admin';

/** Duration to show "Copied" feedback in milliseconds */
const COPY_FEEDBACK_DURATION_MS = 2000;

const OS_LABELS: Record<ConnectOs, string> = {
  macos: 'macOS',
  linux: 'Linux',
  windows: 'Windows',
};

export function detectOs(userAgent: string): ConnectOs {
  if (/Mac|iPhone|iPad/i.test(userAgent)) return 'macos';
  if (/Win/i.test(userAgent)) return 'windows';
  return 'linux';
}

/** The sentence a person hands their agent, pointing at the server's setup document. */
export function agentSentence(agentUrl: string): string {
  return `Set up Sibyl on this machine by following ${agentUrl}`;
}

/**
 * ConnectPanel: the one way to connect a machine to this server.
 *
 * One line at a time: the terminal command for each OS, or the sentence that
 * points an agent at the same steps. Shared by the setup wizard, onboarding,
 * and the dashboard.
 */
export function ConnectPanel() {
  const { data, isLoading, isError } = useConnectInfo();
  // The panel only renders after client-side data loads, so reading the
  // browser here never races server rendering.
  const [initialOs] = useState<ConnectOs>(() =>
    typeof navigator === 'undefined' ? 'macos' : detectOs(navigator.userAgent)
  );

  if (isLoading) {
    return (
      <div
        role="status"
        aria-label="Loading the command"
        className="h-64 animate-pulse bg-sc-bg-highlight"
      />
    );
  }

  if (isError || !data) {
    return (
      <p className="bg-sc-bg-highlight px-6 py-5 text-lg">
        The command didn't load. Check that Sibyl's server is running, then open this again.
      </p>
    );
  }

  return (
    <Tabs defaultValue={initialOs}>
      <TabsList aria-label="Where to run it" className="max-w-full overflow-x-auto max-sm:gap-5!">
        {(Object.keys(OS_LABELS) as ConnectOs[]).map(os => (
          <TabsTrigger key={os} value={os} className={TAB}>
            {OS_LABELS[os]}
          </TabsTrigger>
        ))}
        <TabsTrigger value="agent" className={TAB}>
          agent
        </TabsTrigger>
      </TabsList>
      {(Object.keys(OS_LABELS) as ConnectOs[]).map(os => (
        <TabsContent key={os} value={os}>
          <CopyBlock
            value={data.install[os]}
            label="Copy command"
            note="Paste it in a terminal. It signs you in and teaches Claude Code, Codex and your other agents to use Sibyl."
          />
        </TabsContent>
      ))}
      <TabsContent value="agent">
        <CopyBlock
          value={agentSentence(data.agent_url)}
          label="Copy sentence"
          note="Paste it into Claude Code, Codex or any coding agent. It does the setup and hands you the sign-in."
        />
      </TabsContent>
    </Tabs>
  );
}

const TAB = 'shrink-0 text-lg -outline-offset-3';

function CopyBlock({ value, label, note }: { value: string; label: string; note: string }) {
  const [feedback, setFeedback] = useState<'idle' | 'copied' | 'selected'>('idle');
  const codeRef = useRef<HTMLElement>(null);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setFeedback('copied');
      setTimeout(() => setFeedback('idle'), COPY_FEEDBACK_DURATION_MS);
    } catch {
      // No clipboard access (insecure origin or a denied permission): select
      // the text so a keyboard copy still works.
      const node = codeRef.current;
      const selection = window.getSelection();
      if (node && selection) {
        const range = document.createRange();
        range.selectNodeContents(node);
        selection.removeAllRanges();
        selection.addRange(range);
      }
      setFeedback('selected');
    }
  };

  return (
    <>
      <div className="flex flex-col items-start gap-6 bg-fill-cyan p-6 text-fill-ink">
        <pre className="w-full">
          <code
            ref={codeRef}
            className="font-mono text-lg leading-normal font-medium whitespace-pre-wrap wrap-anywhere sm:text-xl"
          >
            {value}
          </code>
        </pre>
        <button
          type="button"
          onClick={handleCopy}
          aria-label={label}
          className="flex min-h-13 items-center gap-2.5 bg-fill-ink px-6 text-lg font-bold font-wide text-fill-paper outline-fill-ink transition-colors duration-100 hover:bg-fill-slate"
        >
          {feedback === 'copied' ? (
            <Check aria-hidden="true" width={20} height={20} />
          ) : (
            <Copy aria-hidden="true" width={20} height={20} />
          )}
          {feedback === 'copied' ? 'copied' : 'copy'}
        </button>
        {feedback === 'selected' && (
          <p className="font-semibold">Selected. Press Ctrl+C or ⌘C to copy.</p>
        )}
      </div>
      <p aria-live="polite" className="sr-only">
        {feedback === 'copied' ? 'Copied' : ''}
      </p>
      <p className="mt-4 text-lg text-sc-fg-muted">{note}</p>
    </>
  );
}
