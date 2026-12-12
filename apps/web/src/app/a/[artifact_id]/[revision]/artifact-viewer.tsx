'use client';

import { useCallback, useRef, useState } from 'react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { ErrorState } from '@/components/ui/empty-state';
import {
  BarChart3,
  Code,
  Eye,
  GitBranch,
  Link,
  RefreshCw,
  User,
  Users,
} from '@/components/ui/icons';
import { Markdown } from '@/components/ui/markdown';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { type ArtifactRevision, isVisibleTo } from '@/lib/api/artifacts';
import type { AuthMeResponse } from '@/lib/api/auth';
import { useArtifact } from '@/lib/hooks/artifacts';
import { useMe } from '@/lib/hooks/auth';
import { ArtifactComparison } from './artifact-comparison';
import { ArtifactReport, headingSelector, readDocument } from './artifact-report';

interface ViewerProps {
  artifactId: string;
  revision: number;
}

function Loading() {
  return (
    <output className="block py-16 text-center text-sc-fg-muted" aria-busy="true">
      Loading artifact...
    </output>
  );
}

function Unavailable({ retry }: { retry: () => void }) {
  return (
    <ErrorState
      title="Artifact unavailable"
      message="Check the link and make sure you're signed in to the right organization."
      action={
        <Button variant="secondary" onClick={retry} icon={<RefreshCw width={16} height={16} />}>
          Try again
        </Button>
      }
    />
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
  const isPrivate = artifact.visibility === 'private';
  const action = isPrivate ? 'Share with organization' : 'Make private';
  const Audience = isPrivate ? User : Users;

  async function copyLink() {
    try {
      await navigator.clipboard.writeText(`${window.location.origin}/a/${artifactId}/${revision}`);
      toast.success('Link copied');
    } catch {
      toast.error('Could not copy the link. Copy the URL from your address bar.');
    }
  }

  return (
    <article className="py-6 sm:py-8">
      <header className="mb-4 grid items-center gap-3 sm:grid-cols-[1fr_auto]">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm sm:col-span-full">
          <span className="font-mono text-sc-cyan">Revision {revision}</span>
          <span className="inline-flex items-center gap-1.5 text-sc-fg-secondary">
            <Audience width={16} height={16} />
            {isPrivate ? 'Private' : 'Organization'}
          </span>
        </div>
        <h1 className="text-2xl font-bold wrap-anywhere text-sc-fg-primary sm:text-3xl">
          {artifact.title}
        </h1>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="secondary"
            className="min-h-11"
            onClick={copyLink}
            icon={<Link width={16} height={16} className="text-sc-cyan" />}
          >
            Copy link
          </Button>
          {artifact.author_id === me.user.id && (
            <>
              <Button
                variant="ghost"
                className="min-h-11"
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
                    ? `Anyone in ${me.organization?.name ?? 'your organization'} with the link will be able to read revision ${revision}.`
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
      <ArtifactTabs artifact={artifact} me={me} />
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
  const tabClass =
    'min-h-11 max-sm:flex-1 max-sm:flex-col max-sm:gap-1 max-sm:px-1 max-sm:text-xs whitespace-nowrap';

  return (
    <Tabs defaultValue="preview">
      <TabsList aria-label="View as" fullWidth>
        <TabsTrigger value="preview" className={tabClass}>
          <Eye width={16} height={16} /> Preview
        </TabsTrigger>
        {tables.length > 0 && (
          <TabsTrigger value="data" className={tabClass}>
            <BarChart3 width={16} height={16} /> Data
          </TabsTrigger>
        )}
        <TabsTrigger value="text" className={tabClass}>
          <Code width={16} height={16} /> Plain text
        </TabsTrigger>
        {artifact.revision > 1 && (
          <TabsTrigger value="compare" className={tabClass}>
            <GitBranch width={16} height={16} /> Compare
          </TabsTrigger>
        )}
      </TabsList>
      <TabsContent value="preview">
        {headings.length > 1 && (
          <select
            aria-label="Jump to section"
            className="mb-3 max-w-full rounded-md bg-sc-bg-elevated p-2 text-sm text-sc-cyan"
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
          </select>
        )}
        <div ref={indexPreview}>
          <Markdown restricted content={artifact.content} className="wrap-anywhere pt-2" />
        </div>
      </TabsContent>
      {tables.length > 0 && (
        <TabsContent value="data">
          <ArtifactReport tables={tables} />
        </TabsContent>
      )}
      <TabsContent value="text">
        <pre className="pt-2 font-mono text-sm leading-relaxed whitespace-pre-wrap wrap-anywhere text-sc-fg-secondary">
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
