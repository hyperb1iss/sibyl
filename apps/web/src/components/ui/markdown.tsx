'use client';

import { type ComponentPropsWithoutRef, useEffect, useState } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { codeToHtml } from 'shiki';
import { silkCircuitTheme } from '@/lib/shiki-theme';

interface MarkdownProps {
  content: string;
  className?: string;
  restricted?: boolean;
}

// Shared documents must not load remote resources or send code through an HTML renderer.
const restrictedComponents: Components = {
  img: ({ alt }) => <span>{alt}</span>,
  a: ({ href, children }) =>
    href && /^https?:\/\//i.test(href) ? (
      <a
        href={href}
        target="_blank"
        rel="noopener noreferrer nofollow"
        className="text-sc-cyan underline underline-offset-2 hover:text-sc-fg-primary"
      >
        {children}
      </a>
    ) : (
      children
    ),
  code: ({ children }) => <code className="font-mono text-sm">{children}</code>,
  pre: ({ children }) => (
    <pre className="my-4 bg-sc-bg-dark p-4 leading-relaxed whitespace-pre-wrap wrap-anywhere [&_code]:text-sc-fg-primary">
      {children}
    </pre>
  ),
};

// Extended props from react-markdown
interface CodeBlockProps extends ComponentPropsWithoutRef<'code'> {
  inline?: boolean;
  node?: { tagName?: string };
}

// Async code block with shiki highlighting
function CodeBlock({ className, children, inline, ...props }: CodeBlockProps) {
  const [html, setHtml] = useState<string | null>(null);
  const match = /language-(\w+)/.exec(className || '');
  const lang = match?.[1] || 'text';
  const code = String(children).replace(/\n$/, '');

  // Check if this is a code block (not inline)
  // react-markdown passes inline=true for inline code, or we check if code has newlines
  const isBlock = inline === false || (!inline && code.includes('\n'));

  useEffect(() => {
    // Only attempt highlighting for blocks (with or without language)
    if (!isBlock) return;

    codeToHtml(code, {
      lang: match ? lang : 'text',
      theme: silkCircuitTheme,
    })
      .then(setHtml)
      .catch(() => setHtml(null));
  }, [code, lang, match, isBlock]);

  // Inline code (no newlines, not in pre block)
  if (!isBlock) {
    return (
      <code
        className="bg-sc-bg-surface px-1.5 py-0.5 font-mono text-[0.88em] text-sc-fg-primary"
        {...props}
      >
        {children}
      </code>
    );
  }

  // Block code - show highlighted or fallback
  if (html) {
    return (
      <div className="relative group my-4">
        {match && (
          <div className="absolute top-2 right-2 text-xs font-mono text-sc-fg-subtle opacity-0 group-hover:opacity-100 transition-opacity">
            {lang}
          </div>
        )}
        <div
          className="overflow-x-auto [&>pre]:!bg-sc-bg-dark [&>pre]:p-4 [&>pre]:overflow-x-auto [&_code]:text-sm [&_code]:leading-relaxed"
          // biome-ignore lint/security/noDangerouslySetInnerHtml: shiki output is safe
          dangerouslySetInnerHTML={{ __html: html }}
        />
      </div>
    );
  }

  // Fallback while loading
  return (
    <div className="relative group my-4">
      {match && (
        <div className="absolute top-2 right-2 text-xs font-mono text-sc-fg-subtle">{lang}</div>
      )}
      <pre className="overflow-x-auto bg-sc-bg-dark p-4">
        <code className="text-sm font-mono text-sc-fg-primary leading-relaxed">{code}</code>
      </pre>
    </div>
  );
}

export function Markdown({ content, className = '', restricted = false }: MarkdownProps) {
  if (!content) return null;

  return (
    <div className={`${className}`}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          // Everything takes its color from the surface it sits on, so the
          // same text reads on a page, a row or a filled block.
          h1: ({ children }) => (
            <h1 className="mt-8 mb-3 text-3xl leading-tight first:mt-0">{children}</h1>
          ),
          h2: ({ children }) => (
            <h2 className="mt-7 mb-2.5 text-2xl leading-tight first:mt-0">{children}</h2>
          ),
          h3: ({ children }) => (
            <h3 className="mt-6 mb-2 text-xl leading-tight first:mt-0">{children}</h3>
          ),
          h4: ({ children }) => (
            <h4 className="mt-5 mb-1.5 leading-tight first:mt-0">{children}</h4>
          ),
          p: ({ children }) => <p className="mb-4 last:mb-0">{children}</p>,
          ul: ({ children }) => (
            <ul className="mb-4 list-[square] space-y-1.5 pl-5 marker:text-sc-cyan last:mb-0">
              {children}
            </ul>
          ),
          ol: ({ children }) => (
            <ol className="mb-4 list-decimal space-y-1.5 pl-6 marker:font-bold last:mb-0">
              {children}
            </ol>
          ),
          li: ({ children }) => <li className="[&>p]:mb-1.5">{children}</li>,
          a: ({ href, children }) => (
            <a
              href={href}
              target="_blank"
              rel="noopener noreferrer"
              className="underline decoration-2 underline-offset-4 hover:text-sc-cyan"
            >
              {children}
            </a>
          ),
          blockquote: ({ children }) => (
            <blockquote className="my-5 border-l-6 border-fill-violet pl-4.5">
              {children}
            </blockquote>
          ),
          code: CodeBlock,
          // Highlighted code brings its own pre.
          pre: ({ children }) => <>{children}</>,
          hr: () => <hr className="my-7 h-1 border-0 bg-sc-bg-dark" />,
          table: ({ children }) => (
            <div className="my-5 overflow-x-auto">
              <table className="w-full border-separate border-spacing-1">{children}</table>
            </div>
          ),
          thead: ({ children }) => <thead>{children}</thead>,
          tbody: ({ children }) => <tbody>{children}</tbody>,
          tr: ({ children }) => <tr>{children}</tr>,
          th: ({ children }) => (
            <th className="bg-sc-bg-surface px-3.5 py-2 text-left font-bold">{children}</th>
          ),
          td: ({ children }) => (
            <td className="bg-sc-bg-highlight px-3.5 py-2 align-top">{children}</td>
          ),
          strong: ({ children }) => <strong className="font-bold">{children}</strong>,
          em: ({ children }) => <em className="italic">{children}</em>,
          del: ({ children }) => <del className="line-through">{children}</del>,
          img: ({ src, alt }) => <img src={src} alt={alt || ''} className="my-5 max-w-full" />,
          input: ({ checked }) => (
            <input
              type="checkbox"
              checked={checked}
              readOnly
              className="mr-2 size-4 accent-fill-magenta"
            />
          ),
          ...(restricted && restrictedComponents),
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
}
