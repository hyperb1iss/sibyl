'use client';

import { useCallback, useRef, useState } from 'react';
import { toast } from 'sonner';
import { LivingPage } from '@/components/living/living-page';
import { readMessages } from '@/components/living/surface';
import { Button } from '@/components/ui/button';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { Markdown } from '@/components/ui/markdown';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { type ArtifactRevision, isVisibleTo } from '@/lib/api/artifacts';
import type { AuthMeResponse } from '@/lib/api/auth';
import { useArtifact } from '@/lib/hooks/artifacts';
import { useMe } from '@/lib/hooks/auth';
import { ArtifactComparison } from './artifact-comparison';
import { ArtifactReport, Choose, headingSelector, readDocument } from './artifact-report';

interface ViewerProps {
  artifactId: string;
  revision: number;
}

function Loading() {
  return (
    <output className="block animate-pulse pt-8" aria-busy="true">
      <span className="sr-only">Loading artifact...</span>
      <span className="block h-14 w-3/4 bg-sc-bg-elevated" />
      <span className="mt-20 block h-[60vh] bg-sc-bg-elevated" />
    </output>
  );
}

function Unavailable({ retry }: { retry: () => void }) {
  return (
    <div className="pt-8">
      <h1 className="text-display lowercase">Artifact unavailable</h1>
      <p className="mt-6 mb-8 max-w-xl text-xl text-sc-fg-muted">
        Check the link, and that you're signed in to the organization it belongs to.
      </p>
      <Button size="lg" className="lowercase" onClick={retry}>
        Try again
      </Button>
    </div>
  );
}

export function ArtifactViewer({ artifactId, revision }: ViewerProps) {
  const me = useMe();
  if (me.isPending) return <Loading />;
  if (me.isError || !me.data.user) return <Unavailable retry={() => me.refetch()} />;

  return (
    <Snapshot
      key={`${me.data.user.id}:${me.data.organization?.id}:${artifactId}:${revision}`}
      artifactId={artifactId}
      revision={revision}
      me={me.data}
    />
  );
}

function Snapshot({ artifactId, revision, me }: ViewerProps & { me: AuthMeResponse }) {
  const { snapshot, visibility } = useArtifact(artifactId, revision, me);
  const [confirming, setConfirming] = useState(false);
  if (snapshot.isPending || snapshot.fetchStatus !== 'idle') return <Loading />;
  if (
    snapshot.isError ||
    !snapshot.isFetchedAfterMount ||
    !isVisibleTo(snapshot.data, me.user.id)
  ) {
    return <Unavailable retry={() => snapshot.refetch()} />;
  }

  const artifact = snapshot.data;
  const living = readMessages(artifact.content);
  const isPrivate = artifact.visibility === 'private';
  const action = isPrivate ? 'Share with organization' : 'Make private';
  const organization = me.organization?.name ?? 'your organization';

  async function copyLink() {
    try {
      await navigator.clipboard.writeText(`${window.location.origin}/a/${artifactId}/${revision}`);
      toast.success('Link copied');
    } catch {
      toast.error('Could not copy the link. Copy the URL from your address bar.');
    }
  }

  return (
    <article className="pt-8">
      <header className="mb-10">
        <h1
          className={`max-w-[18em] leading-none wrap-anywhere ${
            artifact.title.length > 70
              ? 'text-[clamp(1.875rem,3.4vw,2.75rem)]'
              : 'text-[clamp(2.375rem,5vw,4rem)]'
          }`}
        >
          {artifact.title}
        </h1>
        <p className="mt-5 text-xl text-sc-fg-muted">
          {isPrivate ? 'Only you can read this.' : `Everyone in ${organization} can read this.`}
          {revision > 1 && ` Revision ${revision}.`}
        </p>
        <div className="mt-6 flex flex-wrap gap-1">
          <Button variant="secondary" className="lowercase" onClick={copyLink}>
            Copy link
          </Button>
          {artifact.author_id === me.user.id && (
            <>
              <Button
                variant="secondary"
                className="lowercase"
                onClick={() => setConfirming(true)}
                loading={visibility.isPending}
              >
                {action}
              </Button>
              <ConfirmDialog
                open={confirming}
                onOpenChange={setConfirming}
                title={`${action}?`}
                description={
                  isPrivate
                    ? `Anyone in ${organization} with the link will be able to read revision ${revision}.`
                    : `Only you will be able to read revision ${revision}.`
                }
                confirmLabel={action}
                variant="primary"
                onConfirm={() => {
                  setConfirming(false);
                  visibility.mutate(isPrivate ? 'org' : 'private');
                }}
              />
            </>
          )}
        </div>
      </header>
      {living ? <LivingPage messages={living} /> : <ArtifactTabs artifact={artifact} me={me} />}
    </article>
  );
}

function ArtifactTabs({ artifact, me }: { artifact: ArtifactRevision; me: AuthMeResponse }) {
  const preview = useRef<HTMLDivElement | null>(null);
  const [document, setDocument] = useState<ReturnType<typeof readDocument>>();
  const indexPreview = useCallback((root: HTMLDivElement | null) => {
    preview.current = root;
    if (root) setDocument(readDocument(root));
  }, []);
  const tables = document?.tables ?? [];
  const headings = document?.headings ?? [];
  const tabClass = 'shrink-0 text-lg lowercase -outline-offset-3';

  return (
    <Tabs defaultValue="preview">
      <TabsList aria-label="View as" className="max-w-full overflow-x-auto max-sm:gap-5!">
        <TabsTrigger value="preview" className={tabClass}>
          Preview
        </TabsTrigger>
        {tables.length > 0 && (
          <TabsTrigger value="data" className={tabClass}>
            Data
          </TabsTrigger>
        )}
        <TabsTrigger value="text" className={tabClass}>
          Plain text
        </TabsTrigger>
        {artifact.revision > 1 && (
          <TabsTrigger value="compare" className={tabClass}>
            Compare
          </TabsTrigger>
        )}
      </TabsList>
      <TabsContent value="preview">
        {headings.length > 1 && (
          <Choose
            aria-label="Jump to section"
            className="mb-1 w-full"
            value=""
            onChange={event => {
              const sections = preview.current?.querySelectorAll<HTMLElement>(headingSelector);
              const target = sections?.[Number(event.target.value)];
              if (!target) return;
              target.tabIndex = -1;
              target.focus();
              target.scrollIntoView();
            }}
          >
            <option value="" disabled>
              Jump to section
            </option>
            {headings.map((heading, index) => (
              <option key={index} value={index}>
                {heading}
              </option>
            ))}
          </Choose>
        )}
        <div
          ref={indexPreview}
          className="bg-sc-bg-elevated px-[clamp(1.25rem,6vw,4.5rem)] py-[clamp(1.75rem,5vw,4rem)] text-lg leading-relaxed"
        >
          <Markdown restricted content={artifact.content} className="max-w-[42em] wrap-anywhere" />
        </div>
      </TabsContent>
      {tables.length > 0 && (
        <TabsContent value="data">
          <ArtifactReport tables={tables} />
        </TabsContent>
      )}
      <TabsContent value="text">
        <pre className="bg-sc-bg-elevated p-[clamp(1.25rem,3vw,2.5rem)] font-mono text-sm leading-relaxed whitespace-pre-wrap wrap-anywhere">
          {artifact.content}
        </pre>
      </TabsContent>
      {artifact.revision > 1 && (
        <TabsContent value="compare">
          <ArtifactComparison current={artifact} me={me} />
        </TabsContent>
      )}
    </Tabs>
  );
}
