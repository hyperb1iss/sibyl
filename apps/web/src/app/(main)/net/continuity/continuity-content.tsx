'use client';

import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { isContinuityUrl, SubjectBrief } from '@/components/net/continuity-brief';
import { continuityHref, plural } from '@/components/net/net-format';
import { NetEmpty, PaneErrorState } from '@/components/net/net-panes';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
import { ArrowLeft, Filter, Link as LinkIcon, List, Users } from '@/components/ui/icons';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Skeleton } from '@/components/ui/spinner';
import { type ContinuityBrief, continuityApi } from '@/lib/api/continuity';
import { useProjects } from '@/lib/hooks/work-items';
import { mostRecentProjectId } from '@/lib/project-context';
import { ContinuityFleet, fleetHref } from './continuity-fleet';

const backLink =
  'inline-flex min-h-11 items-center gap-1.5 rounded text-sm text-sc-cyan hover:underline focus-visible:ring-2 focus-visible:ring-sc-cyan sm:min-h-8';

export function ContinuityLoading() {
  return (
    <output aria-label="Loading continuity" aria-busy="true" className="block space-y-4">
      <Skeleton className="h-9 w-48" />
      <Skeleton className="h-48 w-full rounded-xl" />
    </output>
  );
}

function SourceFilter({
  projectId,
  source,
  href,
}: {
  projectId: string;
  source: string;
  href: typeof fleetHref;
}) {
  const router = useRouter();
  return (
    <form
      className="flex min-w-0 flex-1 items-center gap-2"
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
      <div className="min-w-0 flex-1">
        <Input
          key={source}
          type="url"
          name="source_url"
          aria-label="Source URL"
          placeholder="Filter by source URL"
          defaultValue={source}
          onChange={event => event.currentTarget.setCustomValidity('')}
          icon={<LinkIcon className="size-4" aria-hidden="true" />}
          className="h-11 text-sm sm:h-10"
        />
      </div>
      <Button
        type="submit"
        variant="secondary"
        className="h-11 sm:h-10"
        icon={<Filter className="size-4" aria-hidden="true" />}
      >
        Filter
      </Button>
      {source && (
        <Link href={href(projectId)} className={backLink}>
          Clear
        </Link>
      )}
    </form>
  );
}

function Subjects({ projectId, source }: { projectId: string; source: string }) {
  const query = useInfiniteQuery({
    queryKey: ['continuity', 'subjects', projectId, source],
    placeholderData: undefined,
    initialPageParam: '',
    queryFn: ({ pageParam, signal }) =>
      continuityApi.subjects(projectId, source, pageParam, { signal }),
    getNextPageParam: page => page.next_after || undefined,
  });

  if (query.isPending) return <ContinuityLoading />;
  if (query.isError && !query.isFetchNextPageError) {
    return <PaneErrorState what="subjects" onRetry={() => void query.refetch()} />;
  }
  const subjects = query.data?.pages.flatMap(page => page.subjects) ?? [];
  if (!subjects.length) {
    return source ? (
      <NetEmpty title="No matching subjects" description="No subject links to this source." />
    ) : (
      <NetEmpty title="No subjects yet" description="This project has no tracked subjects." />
    );
  }
  return (
    <>
      <Briefs subjects={subjects} source={source} more={query.hasNextPage} />
      {query.hasNextPage && (
        <div className="text-center">
          {query.isFetchNextPageError && (
            <p role="alert" className="mb-2 text-sm text-sc-red">
              Couldn't load more subjects.
            </p>
          )}
          <Button
            variant="secondary"
            loading={query.isFetchingNextPage}
            onClick={() => void query.fetchNextPage()}
          >
            {query.isFetchNextPageError ? 'Retry' : 'Load more subjects'}
          </Button>
        </div>
      )}
    </>
  );
}

function SingleSubject({ projectId, subject }: { projectId: string; subject: string }) {
  const query = useQuery({
    queryKey: ['continuity', 'brief', projectId, subject],
    placeholderData: undefined,
    queryFn: ({ signal }) => continuityApi.brief(projectId, subject, { signal }),
  });
  if (query.isPending) return <ContinuityLoading />;
  if (query.isError) {
    return (
      <ErrorState
        title="Couldn't open this subject"
        message="Check the project and subject in the link or try again."
        action={<Button onClick={() => void query.refetch()}>Retry</Button>}
      />
    );
  }
  return <Briefs subjects={[query.data]} />;
}

function Briefs({
  subjects,
  source,
  more,
}: {
  subjects: ContinuityBrief[];
  source?: string;
  more?: boolean;
}) {
  const reasons = subjects.flatMap(brief => brief.reasons);
  const settled = reasons.filter(reason => reason.settled_revision).length;
  return (
    <section aria-label="Project subjects" className="space-y-3">
      <p className="flex flex-wrap gap-x-4 gap-y-1 text-sm tabular-nums" aria-live="polite">
        <span className="text-sc-fg-secondary">
          {plural(subjects.length, 'subject')}
          {more && ' shown'}
        </span>
        <span className="text-sc-yellow">{reasons.length - settled} open</span>
        <span className="text-sc-green">{settled} settled</span>
      </p>
      {subjects.map(brief => (
        <SubjectBrief
          key={brief.subject}
          brief={brief}
          href={
            source === undefined
              ? undefined
              : continuityHref(brief.project_id, source, brief.subject)
          }
        />
      ))}
    </section>
  );
}

export function ContinuityContent() {
  const params = useSearchParams();
  const router = useRouter();
  const projects = useProjects({ includeArchived: true });
  const requested = params.get('project_id')?.trim();
  const subject = params.get('subject')?.trim();
  const source = params.get('source_url')?.trim() ?? '';
  const fleet = params.get('view') === 'fleet';
  const href = fleet ? fleetHref : continuityHref;
  const rows = projects.data?.entities ?? [];
  const projectId = requested || (subject ? '' : (mostRecentProjectId(rows) ?? rows[0]?.id));
  const unknown = projectId && !rows.some(project => project.id === projectId);

  return (
    <div id="continuity" className="mx-auto max-w-6xl space-y-5 animate-fade-in">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-bold text-sc-fg-primary sm:text-2xl">Continuity</h1>
        {projectId && !subject && (
          <nav
            aria-label="Continuity views"
            className="order-last flex w-full gap-1 rounded-lg bg-sc-bg-elevated p-1 sm:order-none sm:mr-auto sm:w-auto"
          >
            {[
              {
                label: 'Subjects',
                Icon: List,
                url: continuityHref(projectId, source),
                active: !fleet,
              },
              { label: 'Fleet', Icon: Users, url: fleetHref(projectId, source), active: fleet },
            ].map(({ label, Icon, url, active }) => (
              <Link
                key={label}
                href={url}
                aria-current={active ? 'page' : undefined}
                className="inline-flex min-h-11 flex-1 items-center justify-center gap-2 rounded-md px-3 text-sm font-medium text-sc-fg-secondary hover:text-sc-cyan focus-visible:ring-2 focus-visible:ring-sc-cyan aria-[current=page]:bg-sc-bg-highlight aria-[current=page]:text-sc-cyan sm:min-h-8"
              >
                <Icon className="size-4" aria-hidden="true" />
                {label}
              </Link>
            ))}
          </nav>
        )}
        <Link href="/net" className={backLink}>
          <ArrowLeft className="size-4" aria-hidden="true" />
          Net
        </Link>
      </header>
      {projects.isPending ? (
        <ContinuityLoading />
      ) : projects.isError ? (
        <PaneErrorState what="projects" onRetry={() => void projects.refetch()} />
      ) : !rows.length ? (
        <NetEmpty
          title="No projects"
          description="No projects are available in this organization."
        />
      ) : (
        <>
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
            <div className="min-w-0 sm:w-1/3">
              <Select value={projectId} onValueChange={id => router.push(href(id))}>
                <SelectTrigger aria-label="Project" className="h-11 sm:h-10 [&>span]:truncate">
                  <SelectValue placeholder="Choose a project" />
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
              <Link href={href(projectId, source)} className={backLink}>
                <ArrowLeft className="size-4" aria-hidden="true" />
                {fleet ? 'Fleet' : source ? 'Filtered subjects' : 'All subjects'}
              </Link>
            ) : projectId ? (
              <SourceFilter key={projectId} projectId={projectId} source={source} href={href} />
            ) : null}
          </div>
          {!projectId ? (
            <NetEmpty title="Incomplete link" description="A subject needs a project ID." />
          ) : unknown && !projects.data.has_more ? (
            <NetEmpty
              title="Project unavailable"
              description="Check the project link or choose another project."
            />
          ) : subject ? (
            <SingleSubject projectId={projectId} subject={subject} />
          ) : fleet ? (
            <ContinuityFleet
              key={fleetHref(projectId, source)}
              projectId={projectId}
              source={source}
            />
          ) : (
            <Subjects projectId={projectId} source={source} />
          )}
        </>
      )}
    </div>
  );
}
