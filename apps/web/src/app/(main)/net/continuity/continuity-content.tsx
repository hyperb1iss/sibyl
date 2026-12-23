'use client';

import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import type { ReactNode } from 'react';
import { isContinuityUrl, SubjectBrief } from '@/components/net/continuity-brief';
import { continuityHref } from '@/components/net/net-format';
import { NetEmpty, PaneErrorState } from '@/components/net/net-panes';
import { SafeText } from '@/components/net/net-primitives';
import { counted } from '@/components/team/team-format';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { continuityApi } from '@/lib/api/continuity';
import { useProjects } from '@/lib/hooks/work-items';
import { mostRecentProjectId } from '@/lib/project-context';
import { ContinuityFrame, ContinuityLoading } from './continuity-frame';
import { ContinuityOpen } from './continuity-open';

/** Every subject in the project, settled ones included. */
function everythingTrackedHref(projectId: string, source = '', subject = '') {
  return `${continuityHref(projectId, source, subject)}&view=subjects`;
}

type HrefFor = typeof everythingTrackedHref;

function SourceFilter({
  projectId,
  source,
  href,
}: {
  projectId: string;
  source: string;
  href: HrefFor;
}) {
  const router = useRouter();
  return (
    <details open={source !== ''} className="mt-1">
      <summary className="inline-flex min-h-11 cursor-pointer items-center text-sc-fg-muted underline underline-offset-4 hover:text-sc-fg-primary">
        find by link
      </summary>
      <form
        className="mt-1 flex flex-wrap items-center gap-1"
        onSubmit={event => {
          event.preventDefault();
          const input = event.currentTarget.elements.namedItem('source_url') as HTMLInputElement;
          const url = input.value.trim();
          if (url && !isContinuityUrl(url)) {
            input.setCustomValidity('Enter an HTTPS link without credentials.');
            input.reportValidity();
            return;
          }
          router.push(href(projectId, url));
        }}
      >
        <div className="min-w-0 flex-[1_1_16rem]">
          <Input
            key={source}
            type="url"
            name="source_url"
            aria-label="Link"
            placeholder="https://"
            defaultValue={source}
            onChange={event => event.currentTarget.setCustomValidity('')}
          />
        </div>
        <Button type="submit" variant="secondary">
          find
        </Button>
        {source && (
          <Link
            href={href(projectId)}
            className="inline-flex min-h-11 items-center px-4 underline underline-offset-4"
          >
            clear
          </Link>
        )}
      </form>
    </details>
  );
}

function Views({
  projectId,
  source,
  everything,
}: {
  projectId: string;
  source: string;
  everything: boolean;
}) {
  const views = [
    { label: 'still open', url: continuityHref(projectId, source), active: !everything },
    { label: 'everything', url: everythingTrackedHref(projectId, source), active: everything },
  ];
  return (
    <nav aria-label="What to show" className="flex gap-1">
      {views.map(({ label, url, active }) => (
        <Link
          key={label}
          href={url}
          aria-current={active ? 'page' : undefined}
          className={`inline-flex min-h-11 items-center px-4.5 font-semibold font-wide transition-colors duration-100 ${
            active
              ? 'bg-fill-magenta text-fill-ink'
              : 'bg-sc-bg-elevated text-sc-fg-muted hover:bg-sc-bg-surface hover:text-sc-fg-primary'
          }`}
        >
          {label}
        </Link>
      ))}
    </nav>
  );
}

function Everything({
  projectId,
  source,
  controls,
}: {
  projectId: string;
  source: string;
  controls: ReactNode;
}) {
  const query = useInfiniteQuery({
    queryKey: ['continuity', 'subjects', projectId, source],
    placeholderData: undefined,
    initialPageParam: '',
    queryFn: ({ pageParam, signal }) =>
      continuityApi.subjects(projectId, source, pageParam, { signal }),
    getNextPageParam: page => page.next_after || undefined,
  });

  if (query.isPending) {
    return (
      <ContinuityFrame controls={controls}>
        <ContinuityLoading />
      </ContinuityFrame>
    );
  }
  if (query.isError && !query.isFetchNextPageError) {
    return (
      <ContinuityFrame controls={controls}>
        <PaneErrorState what="this list" onRetry={() => void query.refetch()} />
      </ContinuityFrame>
    );
  }
  const subjects = query.data?.pages.flatMap(page => page.subjects) ?? [];
  if (!subjects.length) {
    return (
      <ContinuityFrame headline="nothing watched yet." controls={controls}>
        <NetEmpty
          title={source ? 'nothing came from that link.' : 'no agent is watching anything here.'}
          description={
            source
              ? 'Check the link, or clear it to see the whole project.'
              : 'What agents watch in this project shows up here, open or settled.'
          }
        />
      </ContinuityFrame>
    );
  }
  const reasons = subjects.flatMap(brief => brief.reasons);
  const open = reasons.filter(reason => !reason.settled_revision).length;
  return (
    <ContinuityFrame
      headline={
        // The rest is not loaded yet, so there is nothing to count up to.
        query.hasNextPage
          ? 'everything agents are watching.'
          : `${counted(open, 'thing')} open, ${counted(reasons.length - open, 'thing').split(' ')[0]} settled.`
      }
      controls={controls}
    >
      <section aria-label="Everything watched" className="flex flex-col gap-8">
        {subjects.map(brief => (
          <SubjectBrief
            key={brief.subject}
            brief={brief}
            href={everythingTrackedHref(brief.project_id, source, brief.subject)}
          />
        ))}
      </section>
      {query.hasNextPage && (
        <div className="mt-8 flex flex-wrap items-center gap-4">
          <Button
            variant="secondary"
            loading={query.isFetchingNextPage}
            onClick={() => void query.fetchNextPage()}
          >
            {query.isFetchNextPageError ? 'try again' : 'show more'}
          </Button>
          {query.isFetchNextPageError && (
            <p role="alert" className="text-sc-red">
              The next ones didn't load.
            </p>
          )}
        </div>
      )}
    </ContinuityFrame>
  );
}

function SingleSubject({
  projectId,
  subject,
  controls,
}: {
  projectId: string;
  subject: string;
  controls: ReactNode;
}) {
  const query = useQuery({
    queryKey: ['continuity', 'brief', projectId, subject],
    placeholderData: undefined,
    queryFn: ({ signal }) => continuityApi.brief(projectId, subject, { signal }),
  });
  return (
    <ContinuityFrame headline={<SafeText text={subject} />} controls={controls}>
      {query.isPending ? (
        <ContinuityLoading />
      ) : query.isError ? (
        <ErrorState
          title="that didn't open."
          message="Check the project and the name in the link, or try again."
          action={<Button onClick={() => void query.refetch()}>try again</Button>}
        />
      ) : (
        <SubjectBrief brief={query.data} />
      )}
    </ContinuityFrame>
  );
}

/**
 * What agents are watching in a project and why, so another can pick it up.
 * Opens on what is still open; `?view=subjects` lists everything, and
 * `?subject=` opens one.
 */
export function ContinuityContent() {
  const params = useSearchParams();
  const router = useRouter();
  const projects = useProjects({ includeArchived: true });
  const requested = params.get('project_id')?.trim();
  const subject = params.get('subject')?.trim();
  const source = params.get('source_url')?.trim() ?? '';
  const everything = params.get('view') === 'subjects';
  const href: HrefFor = everything ? everythingTrackedHref : continuityHref;
  const rows = projects.data?.entities ?? [];
  const projectId = requested || (subject ? '' : (mostRecentProjectId(rows) ?? rows[0]?.id));
  const unknown = projectId && !rows.some(project => project.id === projectId);

  if (projects.isPending) {
    return (
      <ContinuityFrame>
        <ContinuityLoading />
      </ContinuityFrame>
    );
  }
  if (projects.isError) {
    return (
      <ContinuityFrame>
        <PaneErrorState what="your projects" onRetry={() => void projects.refetch()} />
      </ContinuityFrame>
    );
  }
  if (!rows.length) {
    return (
      <ContinuityFrame>
        <NetEmpty
          title="no projects yet."
          description="Handoffs belong to a project, and there isn't one you can see."
        />
      </ContinuityFrame>
    );
  }

  const controls = (
    <>
      <div className="flex flex-wrap gap-x-6 gap-y-1">
        <div className="min-w-0 flex-[1_1_14rem] sm:max-w-xs">
          <Select value={projectId} onValueChange={id => router.push(href(id))}>
            <SelectTrigger aria-label="Project" className="[&>span]:truncate">
              <SelectValue placeholder="pick a project" />
            </SelectTrigger>
            <SelectContent>
              {unknown && <SelectItem value={projectId}>{projectId}</SelectItem>}
              {rows.map(project => (
                <SelectItem key={project.id} value={project.id}>
                  {project.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        {projectId && subject ? (
          <Link
            href={href(projectId, source)}
            className="inline-flex min-h-11 items-center underline underline-offset-4"
          >
            {everything ? 'everything' : "what's still open"}
            {source && ' from this link'}
          </Link>
        ) : projectId ? (
          <Views projectId={projectId} source={source} everything={everything} />
        ) : null}
      </div>
      {projectId && !subject && (
        <SourceFilter key={projectId} projectId={projectId} source={source} href={href} />
      )}
    </>
  );

  if (!projectId) {
    return (
      <ContinuityFrame controls={controls}>
        <NetEmpty title="that link is missing its project." description="Pick one to go on." />
      </ContinuityFrame>
    );
  }
  if (unknown && !projects.data.has_more) {
    return (
      <ContinuityFrame controls={controls}>
        <NetEmpty
          title="you can't see that project."
          description="Check the link, or pick another project."
        />
      </ContinuityFrame>
    );
  }
  if (subject) {
    return <SingleSubject projectId={projectId} subject={subject} controls={controls} />;
  }
  const List = everything ? Everything : ContinuityOpen;
  return (
    <List key={href(projectId, source)} projectId={projectId} source={source} controls={controls} />
  );
}
