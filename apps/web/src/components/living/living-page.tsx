'use client';

import { Fragment, type ReactNode, useMemo } from 'react';
import { CATALOG, drawPart } from './catalog';
import { type Part, readSurface } from './surface';

function draw(part: Part | undefined, parts: Map<string, Part>): ReactNode {
  if (!part) return null;
  const children = ((part.props.children as string[] | undefined) ?? []).map(id => (
    <Fragment key={id}>{draw(parts.get(id), parts)}</Fragment>
  ));
  return drawPart(part.component, part.props, children);
}

/** A page an agent composed, filled with what the reader may see right now. */
export function LivingPage({ messages }: { messages: Record<string, unknown>[] }) {
  const { parts, problems } = useMemo(() => readSurface(messages, CATALOG), [messages]);
  if (problems.length > 0) {
    return (
      <div className="bg-sc-bg-elevated px-6.5 py-6">
        <h2 className="text-title">this page doesn't fit together yet.</h2>
        <p className="mt-3 text-lg text-sc-fg-muted">Give this to the agent that wrote it:</p>
        <ul className="mt-4 list-disc pl-6 font-mono text-base leading-relaxed">
          {problems.map(problem => (
            <li key={problem}>{problem}</li>
          ))}
        </ul>
      </div>
    );
  }
  return draw(parts.get('root'), parts);
}
