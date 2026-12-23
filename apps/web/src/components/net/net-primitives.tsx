'use client';

import Link from 'next/link';
import { createContext, useContext, useState } from 'react';
import { agentName } from '@/lib/agent-name';
import { formatActivityTime } from '@/lib/constants/activity';
import { formatDateTime } from '@/lib/constants/formatting';
import { useNow } from '@/lib/hooks/now';
import {
  BODY_PREVIEW_LINES,
  bodyPreview,
  bodySegments,
  channelParts,
  controlLabel,
  controlName,
  netHref,
  visibleText,
} from './net-format';

/** Member handles by user id; empty until the directory loads. */
export const HandlesContext = createContext<Map<string, string>>(new Map());

/**
 * Who said it. Once the directory knows them, the name opens their inbox: the
 * address their agents answer to.
 */
export function AuthorName({ userId, name }: { userId: string; name: string }) {
  const handle = useContext(HandlesContext).get(userId);
  if (!handle) return <SafeText text={name} />;
  const inbox = `@${handle}`;
  return (
    <Link
      href={netHref(inbox)}
      title={`Their inbox: agents reach them at ${visibleText(inbox)}`}
      className="hover:underline hover:underline-offset-4"
    >
      <SafeText text={name} />
    </Link>
  );
}

/** A channel name with its `@` or `#` set back, so the name itself leads. */
export function ChannelName({ channel, className = '' }: { channel: string; className?: string }) {
  const { sigil, name } = channelParts(channel);
  return (
    <span className={`min-w-0 truncate ${className}`}>
      {sigil && <span className="mr-px font-normal opacity-80">{sigil}</span>}
      {name}
    </span>
  );
}

/**
 * Short client-supplied text (a name, an agent label, a thread key) shown
 * the way bodies are: hidden characters as marks, isolated in <bdi> so a
 * right-to-left override cannot reorder it or the text around it.
 */
export function SafeText({ text }: { text: string }) {
  return (
    <bdi>
      <PlainText text={text} />
    </bdi>
  );
}

/** The label an agent's client gave it, such as `claude-code`: a claim, not an identity. */
export function AgentLabel({ agent, session }: { agent: string; session?: string | null }) {
  return (
    <span
      title={
        session
          ? `Its client calls it ${visibleText(agent)}. Session ${visibleText(session)}`
          : `Its client calls it ${visibleText(agent)}`
      }
    >
      <SafeText text={agentName(agent)} />
    </span>
  );
}

/**
 * "3m ago", kept current by the shared clock. Its own component, so the tick
 * re-renders only the timestamps, never the rows around them.
 */
export function RelativeTime({ iso, className }: { iso: string; className?: string }) {
  const now = useNow();
  return (
    <time dateTime={iso} title={formatDateTime(iso)} className={className}>
      {formatActivityTime(iso, now)}
    </time>
  );
}

/** `emojiJoins` lets a joiner inside an emoji sequence through; bodies only. */
function PlainText({ text, emojiJoins = false }: { text: string; emojiJoins?: boolean }) {
  return (
    <>
      {bodySegments(text, { emojiJoins }).map((segment, index) =>
        segment.kind === 'text' ? (
          // Segments are positional slices of one string, so the index is stable.
          <span key={index}>{segment.text}</span>
        ) : (
          <abbr
            key={index}
            title={`Hidden character ${controlLabel(segment.code)}`}
            className="mx-px inline-block rounded-sm bg-fill-yellow px-1 align-[0.1em] font-mono text-[0.68em] leading-normal font-semibold text-fill-ink no-underline"
          >
            {controlName(segment.code)}
          </abbr>
        )
      )}
    </>
  );
}

/**
 * A message body as plain text: newlines kept, nothing interpreted, hidden
 * control characters shown as marks. Long bodies open collapsed.
 */
export function MessageBody({ body }: { body: string }) {
  const preview = bodyPreview(body);
  const [expanded, setExpanded] = useState(false);
  const collapsed = preview !== null && !expanded;

  return (
    <div className="min-w-0">
      <p className="text-lg leading-snug whitespace-pre-wrap [overflow-wrap:anywhere]">
        <PlainText text={collapsed ? preview.preview : body} emojiJoins />
        {collapsed && ' …'}
      </p>
      {preview && (
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded(value => !value)}
          className="inline-flex min-h-11 items-center font-semibold underline underline-offset-4"
        >
          {expanded
            ? 'show less'
            : preview.lines > BODY_PREVIEW_LINES
              ? `show all ${preview.lines.toLocaleString('en-US')} lines`
              : 'show the whole message'}
        </button>
      )}
    </div>
  );
}

/** A command to copy into a terminal. */
export function CommandLine({ command }: { command: string }) {
  return (
    <pre className="bg-sc-bg-highlight px-4 py-3 pl-9 -indent-5 text-left font-mono text-base leading-snug whitespace-pre-wrap [overflow-wrap:anywhere]">
      <span aria-hidden="true" className="text-sc-fg-muted select-none">
        ${' '}
      </span>
      <code>{command}</code>
    </pre>
  );
}
