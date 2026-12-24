'use client';

import Link from 'next/link';
import { type FormEvent, use, useId, useRef, useState } from 'react';
import { toast } from 'sonner';
import { ROUTE_CONFIG, useSetBreadcrumb } from '@/components/layout/breadcrumb';
import { Disclosure, Facts } from '@/components/memory/disclosure';
import { RelativeTime } from '@/components/net/net-primitives';
import { plain, withoutTitle } from '@/components/sources/document-text';
import { sourcePlace } from '@/components/sources/source-words';
import { SourceDetailSkeleton } from '@/components/sources/sources-skeleton';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
import { ExternalLink } from '@/components/ui/icons';
import { Input, Label, Textarea } from '@/components/ui/input';
import { KindHex } from '@/components/ui/kind-hex';
import { Markdown } from '@/components/ui/markdown';
import { failureReason } from '@/lib/api/failure-reason';
import type { FullPageResponse } from '@/lib/api/search';
import { entityHref, getEntityLabel } from '@/lib/constants/entities';
import { useDocumentEntities, useFullPage, useUpdateDocument } from '@/lib/hooks';

const MEMORIES_SHOWN = 12;
const TEXT_LINK = 'inline-flex min-h-11 items-center gap-2 underline underline-offset-4';

interface DocumentPageProps {
  params: Promise<{ id: string; docId: string }>;
}

export default function DocumentPage({ params }: DocumentPageProps) {
  const { id: sourceId, docId } = use(params);
  const { data: page, error } = useFullPage(docId);
  const { data: memories } = useDocumentEntities(docId);
  const [editing, setEditing] = useState(false);
  const textRef = useRef<HTMLDivElement>(null);

  useSetBreadcrumb([
    { label: ROUTE_CONFIG[''].label, href: '/' },
    { label: ROUTE_CONFIG.sources.label, href: '/sources' },
    { label: page?.source_name || 'source', href: `/sources/${sourceId}`, isName: true },
    { label: page?.title || 'Document' },
  ]);

  if (error) {
    return (
      <ErrorState
        title="That page did not load"
        message={failureReason(error)}
        action={
          <Link
            href={`/sources/${sourceId}`}
            className="font-semibold underline underline-offset-4"
          >
            see the other pages
          </Link>
        }
      />
    );
  }
  if (!page) return <SourceDetailSkeleton label="Loading the page" />;

  const goTo = (heading: string) => {
    const match = [...(textRef.current?.querySelectorAll('h1, h2, h3, h4') ?? [])].find(
      element => plain(element.textContent ?? '') === plain(heading)
    );
    match?.scrollIntoView({ block: 'start' });
  };
  const headings = page.headings.filter(heading => plain(heading) !== plain(page.title));
  const connected = memories?.entities ?? [];

  if (editing) return <EditPage page={page} onDone={() => setEditing(false)} />;

  return (
    <div className="grid gap-x-14 gap-y-10 lg:grid-cols-[minmax(0,1fr)_17rem]">
      <article className="min-w-0">
        <h1 className="max-w-[18em] text-[clamp(2.375rem,4.3vw,3.875rem)] leading-[0.98] break-words">
          {page.title}
        </h1>
        <p className="mt-4 flex flex-wrap items-center gap-x-6 text-lg text-sc-fg-muted">
          <span>
            {page.word_count.toLocaleString('en-US')} words, read{' '}
            <RelativeTime iso={page.crawled_at} />
          </span>
          {/^https?:/.test(page.url) && (
            <a href={page.url} target="_blank" rel="noopener noreferrer" className={TEXT_LINK}>
              the original
              <ExternalLink width={18} height={18} aria-label="opens in a new tab" />
            </a>
          )}
          <button type="button" onClick={() => setEditing(true)} className={TEXT_LINK}>
            edit
          </button>
        </p>
        <div
          ref={textRef}
          className="mt-8 text-lg leading-relaxed [&_:is(h1,h2,h3,h4)]:scroll-mt-6"
        >
          <Markdown
            content={withoutTitle(page.content, page.title)}
            className="max-w-[42em] [overflow-wrap:anywhere]"
          />
        </div>
      </article>

      <aside className="flex flex-col gap-10 lg:sticky lg:top-header lg:max-h-[calc(100dvh-9rem)] lg:self-start lg:overflow-y-auto">
        {connected.length > 0 && (
          <section aria-labelledby="memories-heading">
            <h2 id="memories-heading" className="mb-3 text-xl">
              connected to {connected.length}
            </h2>
            <ul className="flex flex-col gap-0.5">
              {connected.slice(0, MEMORIES_SHOWN).map(memory => (
                <li key={memory.id}>
                  <Link
                    href={entityHref(memory.id, memory.entity_type)}
                    className="flex min-h-12 items-center gap-3 bg-sc-bg-elevated px-3.5 py-2 font-semibold -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
                  >
                    <KindHex type={memory.entity_type} size="sm" labelled={false} />
                    <span className="min-w-0">
                      <span className="sr-only">{getEntityLabel(memory.entity_type)}: </span>
                      {memory.name}
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
            {connected.length > MEMORIES_SHOWN && (
              <p className="mt-2 text-sc-fg-muted">
                and {connected.length - MEMORIES_SHOWN} more in the graph
              </p>
            )}
          </section>
        )}
        {headings.length > 1 && (
          <nav aria-labelledby="outline-heading" className="max-lg:order-first max-lg:hidden">
            <h2 id="outline-heading" className="mb-2 text-xl">
              on this page
            </h2>
            <ul>
              {headings.map((heading, index) => (
                <li key={`${index}-${heading}`}>
                  <button
                    type="button"
                    onClick={() => goTo(heading)}
                    className="min-h-11 w-full py-1.5 text-left leading-snug text-sc-fg-muted hover:text-sc-fg-primary"
                  >
                    {heading.replace(/[*_`#]/g, '')}
                  </button>
                </li>
              ))}
            </ul>
          </nav>
        )}
      </aside>

      <div className="flex min-w-0 flex-col gap-1">
        {page.links.length > 0 && (
          <Disclosure label={page.links.length === 1 ? 'one link' : `${page.links.length} links`}>
            <ul>
              {page.links.map(link => (
                <li key={link}>
                  <a
                    href={link}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="block py-2.5 break-all text-sc-fg-muted hover:text-sc-fg-primary hover:underline"
                  >
                    {sourcePlace(link)}
                  </a>
                </li>
              ))}
            </ul>
          </Disclosure>
        )}
        <Disclosure label="details">
          <Facts
            rows={[
              { label: 'address', value: page.url },
              { label: 'code in', value: page.code_languages.join(', ') },
              { label: 'tokens', value: page.token_count.toLocaleString('en-US') },
              { label: 'ID', value: page.document_id, mono: true },
            ]}
          />
        </Disclosure>
      </div>
    </div>
  );
}

function EditPage({ page, onDone }: { page: FullPageResponse; onDone: () => void }) {
  const id = useId();
  const update = useUpdateDocument();
  const [title, setTitle] = useState(page.title);
  const [content, setContent] = useState(page.content);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    const updates = {
      ...(title.trim() && title.trim() !== page.title ? { title: title.trim() } : {}),
      ...(content !== page.content ? { content } : {}),
    };
    if (Object.keys(updates).length === 0) {
      onDone();
      return;
    }
    try {
      await update.mutateAsync({ documentId: page.document_id, updates });
      toast.success('Saved');
      onDone();
    } catch (error) {
      toast.error('That did not save', { description: failureReason(error) });
    }
  };

  return (
    <form onSubmit={save} className="flex max-w-4xl flex-col gap-6">
      <h1 className="text-display">edit this page</h1>
      <div>
        <Label htmlFor={`${id}-title`}>title</Label>
        <Input
          id={`${id}-title`}
          required
          autoFocus
          value={title}
          onChange={event => setTitle(event.target.value)}
          onKeyDown={event => {
            if (event.key !== 'Escape') return;
            if (title === page.title && content === page.content) onDone();
            else setTitle(page.title);
          }}
          className="text-xl font-semibold"
        />
      </div>
      <div>
        <Label
          htmlFor={`${id}-text`}
          description="Markdown. Your changes stay when Sibyl goes back to the site."
        >
          text
        </Label>
        <Textarea
          id={`${id}-text`}
          monospace
          value={content}
          onChange={event => setContent(event.target.value)}
          className="min-h-[55dvh] resize-y text-base leading-relaxed"
        />
      </div>
      <div className="flex gap-1">
        <Button type="submit" size="lg" loading={update.isPending}>
          save
        </Button>
        <Button size="lg" variant="secondary" onClick={onDone}>
          cancel
        </Button>
      </div>
    </form>
  );
}
