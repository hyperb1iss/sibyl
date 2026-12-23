'use client';

import Link from 'next/link';
import type { ReactNode } from 'react';
import { useEffect, useMemo, useState } from 'react';
import { MemoryHomeSkeleton } from '@/components/suspense-boundary';
import { EntityBadge } from '@/components/ui/badge';
import {
  ArrowRight,
  Database,
  Eye,
  FileText,
  type IconComponent,
  Key,
  LightBulb,
  Search,
  Upload,
  Users,
  WarningCircle,
  Xmark,
} from '@/components/ui/icons';
import type {
  MemoryAuditEvent,
  MemoryScope,
  MemorySpace,
  RawCaptureSummary,
} from '@/lib/api/memory';
import { formatDistanceToNow } from '@/lib/constants/formatting';
import { useMemoryAudit, useMemorySpaces, useRawCaptures } from '@/lib/hooks/memory';
import { useProjectContext } from '@/lib/project-context';
import { MemoryActivityFeed } from './memory-activity-feed';
import { type MemoryScopeFilter, MemoryScopeSwitcher } from './memory-scope-switcher';

const MEMORY_SCOPE_VALUES = new Set<MemoryScope>([
  'private',
  'delegated',
  'project',
  'team',
  'organization',
  'shared',
  'public',
]);

function stringFromMetadata(metadata: Record<string, unknown>, keys: string[]): string | null {
  for (const key of keys) {
    const value = metadata[key];
    if (typeof value === 'string' && value.trim()) {
      return value;
    }
  }
  return null;
}

function normalizeMemoryScope(value: string | null | undefined): MemoryScope | null {
  return value && MEMORY_SCOPE_VALUES.has(value as MemoryScope) ? (value as MemoryScope) : null;
}

function captureScope(capture: RawCaptureSummary): MemoryScope | null {
  return normalizeMemoryScope(
    capture.memory_scope ??
      stringFromMetadata(capture.metadata, ['memory_scope', 'target_memory_scope', 'scope'])
  );
}

function matchesScope(scope: MemoryScopeFilter, value: string | null | undefined): boolean {
  return scope === 'all' || normalizeMemoryScope(value) === scope;
}

function matchesCaptureScope(scope: MemoryScopeFilter, capture: RawCaptureSummary): boolean {
  return scope === 'all' || captureScope(capture) === scope;
}

function eventIsRecall(event: MemoryAuditEvent): boolean {
  return event.action.includes('recall') || event.action.includes('context_pack');
}

function eventIsAgentAccess(event: MemoryAuditEvent): boolean {
  return event.action.includes('access') || event.source_surface === 'mcp_context';
}

function surfaceLabel(surface: string | null): string {
  if (!surface) return 'Unknown';
  if (surface === 'cli') return 'CLI';
  if (surface === 'mcp') return 'MCP';
  return surface
    .split(/[_\-\s]+/)
    .filter(Boolean)
    .map(part => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
}

function captureMeta(capture: RawCaptureSummary): string {
  const scope = captureScope(capture);
  const pieces = [
    scope,
    surfaceLabel(capture.capture_surface),
    capture.created_at ? formatDistanceToNow(capture.created_at) : null,
  ].filter(Boolean);
  return pieces.join(' · ');
}

function scopeCounts(
  captures: RawCaptureSummary[],
  events: MemoryAuditEvent[],
  spaces: MemorySpace[]
): Partial<Record<MemoryScopeFilter, number>> {
  const counts: Partial<Record<MemoryScopeFilter, number>> = {
    all: captures.length + events.length + spaces.length,
  };

  for (const scope of MEMORY_SCOPE_VALUES) {
    counts[scope] =
      captures.filter(capture => captureScope(capture) === scope).length +
      events.filter(event => normalizeMemoryScope(event.memory_scope) === scope).length +
      spaces.filter(space => space.memory_scope === scope).length;
  }

  return counts;
}

function scopeDot(scope: MemoryScope | null): string {
  switch (scope) {
    case 'private':
      return 'bg-sc-violet';
    case 'delegated':
      return 'bg-sc-violet';
    case 'project':
      return 'bg-sc-cyan';
    case 'team':
      return 'bg-sc-coral';
    case 'organization':
      return 'bg-sc-yellow';
    case 'shared':
      return 'bg-sc-green';
    case 'public':
      return 'bg-sc-red';
    default:
      return 'bg-sc-fg-subtle/50';
  }
}

interface HeroProps {
  captureCount: number;
  unlinkedCount: number;
  recallCount: number;
  agentReaders: number;
  scopeChip: string | null;
}

function MemoryHero({
  captureCount,
  unlinkedCount,
  recallCount,
  agentReaders,
  scopeChip,
}: HeroProps) {
  return (
    <div className="relative overflow-hidden rounded-lg bg-sc-bg-elevated px-4 py-3">
      <div className="pointer-events-none absolute -top-12 -right-12 h-32 w-32 rounded-full bg-sc-bg-highlight blur-2xl" />
      <div className="pointer-events-none absolute -bottom-8 -left-8 h-24 w-24 rounded-full bg-sc-bg-highlight blur-2xl" />

      <div className="relative flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-fill-violet text-fill-ink">
            <Database width={16} height={16} className="text-fill-ink" />
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-base font-semibold text-sc-fg-primary">Memory Workspace</h1>
              {scopeChip && (
                <span className="bg-fill-magenta px-2 py-0.5 text-xs font-medium text-fill-ink">
                  {scopeChip}
                </span>
              )}
            </div>
            <p className="text-xs text-sc-fg-muted">
              Saved memory, imports, recall, and source-grounded synthesis.
            </p>
          </div>
        </div>
        <div className="flex flex-wrap gap-x-4 gap-y-1 pl-10 text-xs sm:pl-0">
          <HeroStat icon={Database} tone="cyan" value={captureCount} label="captures" />
          <HeroStat icon={WarningCircle} tone="yellow" value={unlinkedCount} label="unlinked" />
          <HeroStat icon={Search} tone="coral" value={recallCount} label="recalls" />
          <HeroStat icon={Key} tone="purple" value={agentReaders} label="readers" />
        </div>
      </div>
    </div>
  );
}

function HeroStat({
  icon: Icon,
  tone,
  value,
  label,
  pulse = false,
}: {
  icon: IconComponent;
  tone: 'cyan' | 'purple' | 'coral' | 'yellow' | 'green';
  value: number;
  label: string;
  pulse?: boolean;
}) {
  const toneClass = {
    cyan: 'text-sc-cyan',
    purple: 'text-sc-violet',
    coral: 'text-sc-coral',
    yellow: 'text-sc-yellow',
    green: 'text-sc-green',
  }[tone];

  return (
    <div className="flex items-center gap-2">
      <Icon width={14} height={14} className={`${toneClass} shrink-0`} />
      <span className="text-sc-fg-muted">
        <span
          className={`font-semibold text-sc-fg-primary ${pulse ? 'animate-pulse' : ''}`}
          suppressHydrationWarning
        >
          {value}
        </span>{' '}
        {label}
      </span>
    </div>
  );
}

const EXPLAINER_DISMISSED_KEY = 'sibyl:memory-explainer-dismissed';

function MemoryExplainer({ onDismiss }: { onDismiss: () => void }) {
  const concepts: Array<{
    icon: IconComponent;
    tone: 'cyan' | 'yellow' | 'coral' | 'purple';
    title: string;
    body: string;
  }> = [
    {
      icon: Database,
      tone: 'cyan',
      title: 'Captures',
      body: 'Raw memory written from CLI, MCP, the web, or imports. Source of truth.',
    },
    {
      icon: Search,
      tone: 'coral',
      title: 'Recalls',
      body: 'Times an agent or person pulled memory back to use it in a prompt.',
    },
    {
      icon: Eye,
      tone: 'purple',
      title: 'Inspections',
      body: 'Optional source visits to inspect saved content, history, and correction controls.',
    },
  ];

  return (
    <div className="relative rounded-xl bg-sc-bg-elevated p-3">
      <button
        type="button"
        onClick={onDismiss}
        className="absolute top-2 right-2 rounded p-1 text-sc-fg-subtle transition-colors duration-200 hover:bg-sc-bg-surface hover:text-sc-fg-primary"
        aria-label="Dismiss memory explainer"
      >
        <Xmark width={12} height={12} />
      </button>
      <p className="mb-2 text-xs font-medium text-sc-fg-subtle">What you're looking at</p>
      <div className="grid gap-2 sm:grid-cols-3">
        {concepts.map(concept => {
          const toneClass = {
            cyan: 'text-sc-cyan',
            yellow: 'text-sc-yellow',
            coral: 'text-sc-coral',
            purple: 'text-sc-violet',
          }[concept.tone];
          const Icon = concept.icon;
          return (
            <div key={concept.title} className="flex items-start gap-2">
              <Icon width={14} height={14} className={`${toneClass} mt-0.5 shrink-0`} />
              <div className="min-w-0">
                <p className="text-xs font-semibold text-sc-fg-primary">{concept.title}</p>
                <p className="text-xs leading-snug text-sc-fg-muted">{concept.body}</p>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function PrimaryActionTile({
  href,
  icon: Icon,
  label,
  description,
  tone,
  badge,
}: {
  href: string;
  icon: IconComponent;
  label: string;
  description: string;
  tone: 'purple' | 'cyan' | 'coral';
  badge?: string;
}) {
  const toneClasses = {
    purple: {
      ring: 'hover:bg-sc-bg-surface',
      tint: 'from-sc-purple/12 to-transparent',
      icon: 'bg-fill-magenta text-fill-ink',
      arrow: 'text-sc-violet',
      badge: 'bg-fill-magenta text-fill-ink',
    },
    cyan: {
      ring: 'hover:bg-sc-bg-surface',
      tint: 'from-sc-cyan/12 to-transparent',
      icon: 'bg-fill-cyan text-fill-ink',
      arrow: 'text-sc-cyan',
      badge: 'bg-fill-cyan text-fill-ink',
    },
    coral: {
      ring: 'hover:bg-sc-bg-surface',
      tint: 'from-sc-coral/12 to-transparent',
      icon: 'bg-fill-coral text-fill-ink',
      arrow: 'text-sc-coral',
      badge: 'bg-fill-coral text-fill-ink',
    },
  }[tone];

  return (
    <Link
      href={href}
      className={`group relative overflow-hidden rounded-xl bg-sc-bg-elevated p-4 transition-all duration-200 ${toneClasses.ring}`}
    >
      <div
        className={`pointer-events-none absolute inset-0 bg-sc-bg-elevated ${toneClasses.tint} opacity-60 transition-opacity group-hover:opacity-100`}
      />
      <div className="relative flex items-start gap-3">
        <div
          className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-lg ${toneClasses.icon}`}
        >
          <Icon width={18} height={18} />
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <h3 className="text-sm font-semibold text-sc-fg-primary">{label}</h3>
            {badge && (
              <span className={`px-1.5 py-0.5 text-xs font-medium ${toneClasses.badge}`}>
                {badge}
              </span>
            )}
          </div>
          <p className="mt-1 text-xs leading-relaxed text-sc-fg-muted">{description}</p>
        </div>
        <ArrowRight
          width={16}
          height={16}
          className={`mt-1 shrink-0 transition-transform group-hover:translate-x-1 ${toneClasses.arrow}`}
        />
      </div>
    </Link>
  );
}

function Panel({
  title,
  count,
  icon: Icon,
  iconTone,
  children,
  action,
}: {
  title: string;
  count?: number;
  icon?: IconComponent;
  iconTone?: 'cyan' | 'purple' | 'coral' | 'yellow' | 'green';
  children: ReactNode;
  action?: ReactNode;
}) {
  const iconColor = {
    cyan: 'text-sc-cyan',
    purple: 'text-sc-violet',
    coral: 'text-sc-coral',
    yellow: 'text-sc-yellow',
    green: 'text-sc-green',
  }[iconTone ?? 'cyan'];

  return (
    <section className="rounded-xl bg-sc-bg-elevated overflow-hidden">
      <header className="flex items-center justify-between gap-3 border-b-4 border-sc-bg-dark px-4 py-2.5">
        <div className="flex items-center gap-2 min-w-0">
          {Icon && <Icon width={14} height={14} className={`${iconColor} shrink-0`} />}
          <h2 className="text-sm font-semibold text-sc-fg-primary truncate">{title}</h2>
          {typeof count === 'number' && (
            <span className="bg-sc-bg-highlight px-2 py-0.5 text-xs font-medium text-sc-fg-muted">
              {count}
            </span>
          )}
        </div>
        {action}
      </header>
      {children}
    </section>
  );
}

function CaptureRows({
  captures,
  emptyLabel,
  linkToReview = false,
}: {
  captures: RawCaptureSummary[];
  emptyLabel: string;
  linkToReview?: boolean;
}) {
  if (captures.length === 0) {
    return (
      <div className="px-4 py-6 text-center">
        <p className="text-sm text-sc-fg-muted">{emptyLabel}</p>
      </div>
    );
  }

  return (
    <div className="divide-y-4 divide-sc-bg-dark">
      {captures.map(capture => {
        const scope = captureScope(capture);
        const body = (
          <>
            <div className="flex items-center gap-2 min-w-0">
              <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${scopeDot(scope)}`} />
              <div className="min-w-0">
                <p className="truncate text-sm font-medium text-sc-fg-primary group-hover:text-sc-cyan transition-colors">
                  {capture.title}
                </p>
                <p className="mt-0.5 truncate text-xs text-sc-fg-subtle">{captureMeta(capture)}</p>
              </div>
            </div>
            <EntityBadge type={capture.entity_type} />
          </>
        );

        const href = linkToReview
          ? `/memory/captures?id=${encodeURIComponent(capture.id)}`
          : `/memory/sources/${encodeURIComponent(capture.id)}`;

        return (
          <Link
            key={capture.id}
            href={href}
            className="group grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 px-4 py-2.5 transition-colors duration-200 hover:bg-sc-bg-surface"
          >
            {body}
          </Link>
        );
      })}
    </div>
  );
}

function MemorySpacesPanel({ spaces }: { spaces: MemorySpace[] }) {
  if (spaces.length === 0) {
    return (
      <Panel title="Memory Spaces" icon={Users} iconTone="cyan">
        <p className="px-4 py-6 text-center text-sm text-sc-fg-muted">
          No memory spaces in this scope
        </p>
      </Panel>
    );
  }

  return (
    <Panel title="Memory Spaces" icon={Users} iconTone="cyan" count={spaces.length}>
      <div className="divide-y-4 divide-sc-bg-dark">
        {spaces.slice(0, 5).map(space => {
          const memberCount = space.members.length;
          return (
            <Link
              key={space.id}
              href={`/memory?space=${encodeURIComponent(space.id)}`}
              className="group flex items-center justify-between gap-3 px-4 py-2.5 transition-colors duration-200 hover:bg-sc-bg-surface"
            >
              <div className="flex items-center gap-2 min-w-0">
                <span
                  className={`h-1.5 w-1.5 shrink-0 rounded-full ${scopeDot(space.memory_scope)}`}
                />
                <div className="min-w-0">
                  <p className="truncate text-sm font-medium text-sc-fg-primary group-hover:text-sc-cyan transition-colors">
                    {space.name}
                  </p>
                  <p className="mt-0.5 truncate text-xs text-sc-fg-subtle">
                    {space.memory_scope}
                    {space.scope_key ? ` · ${space.scope_key}` : ''} · {memberCount}{' '}
                    {memberCount === 1 ? 'reader' : 'readers'}
                  </p>
                </div>
              </div>
              {space.state === 'disabled' && (
                <span className="rounded bg-fill-yellow px-1.5 py-0.5 text-xs font-medium text-fill-ink">
                  disabled
                </span>
              )}
            </Link>
          );
        })}
      </div>
    </Panel>
  );
}

function AgentAccessPanel({
  events,
  spaces,
}: {
  events: MemoryAuditEvent[];
  spaces: MemorySpace[];
}) {
  const members = spaces.flatMap(space =>
    space.members.map(member => ({
      ...member,
      spaceName: space.name,
      scope: space.memory_scope,
    }))
  );

  if (events.length === 0 && members.length === 0) {
    return (
      <Panel title="Agent Access" icon={Key} iconTone="purple">
        <div className="px-4 py-6 text-center">
          <Key width={20} height={20} className="mx-auto mb-2 text-sc-fg-subtle/40" />
          <p className="text-sm text-sc-fg-muted">No agent access previews yet</p>
          <p className="mt-1 text-xs text-sc-fg-subtle">Delegated readers will appear here</p>
        </div>
      </Panel>
    );
  }

  return (
    <Panel title="Agent Access" icon={Key} iconTone="purple" count={events.length + members.length}>
      <div className="divide-y-4 divide-sc-bg-dark">
        {events.slice(0, 3).map(event => (
          <article key={event.id} className="px-4 py-2.5">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="truncate text-sm font-medium text-sc-fg-primary">
                  {event.policy_reason || 'access preview'}
                </p>
                <p className="mt-0.5 truncate text-xs text-sc-fg-subtle">
                  {event.source_surface || 'memory access'} · {event.memory_scope || 'scope'}
                </p>
              </div>
              <Key width={13} height={13} className="mt-1 shrink-0 text-sc-violet" />
            </div>
          </article>
        ))}
        {members.slice(0, 4).map(member => (
          <article key={member.id} className="px-4 py-2.5">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="truncate text-sm font-medium text-sc-fg-primary">
                  {member.principal_type}:{member.principal_id}
                </p>
                <p className="mt-0.5 truncate text-xs text-sc-fg-subtle">
                  {member.spaceName} · {member.scope}
                </p>
              </div>
              <span className="rounded bg-fill-magenta px-1.5 py-0.5 text-xs font-medium text-fill-ink shrink-0">
                {member.role}
              </span>
            </div>
          </article>
        ))}
      </div>
    </Panel>
  );
}

export function MemoryHome() {
  const [scope, setScope] = useState<MemoryScopeFilter>('all');
  const [explainerDismissed, setExplainerDismissed] = useState(false);

  useEffect(() => {
    if (typeof window !== 'undefined') {
      setExplainerDismissed(window.localStorage.getItem(EXPLAINER_DISMISSED_KEY) === 'true');
    }
  }, []);

  function dismissExplainer() {
    setExplainerDismissed(true);
    if (typeof window !== 'undefined') {
      window.localStorage.setItem(EXPLAINER_DISMISSED_KEY, 'true');
    }
  }

  const { selectedProjects, isAll, scopeReady } = useProjectContext();
  const projectIds = isAll ? undefined : selectedProjects;
  const captureOptions = { enabled: scopeReady, keepPreviousResults: false };
  const capturesQuery = useRawCaptures({ project_ids: projectIds, limit: 24 }, captureOptions);
  const importsQuery = useRawCaptures(
    { project_ids: projectIds, capture_surface: 'source_import', limit: 8 },
    captureOptions
  );
  const reflectionsQuery = useRawCaptures(
    {
      project_ids: projectIds,
      capture_surface: 'reflection_candidate',
      review_state: 'pending',
      limit: 8,
    },
    captureOptions
  );
  const auditQuery = useMemoryAudit({ limit: 50 });
  const spacesQuery = useMemorySpaces();

  const captures = useMemo(
    () =>
      (capturesQuery.data?.captures ?? []).filter(capture => matchesCaptureScope(scope, capture)),
    [capturesQuery.data?.captures, scope]
  );
  const imports = useMemo(
    () =>
      (importsQuery.data?.captures ?? []).filter(capture => matchesCaptureScope(scope, capture)),
    [importsQuery.data?.captures, scope]
  );
  const reflections = useMemo(
    () =>
      (reflectionsQuery.data?.captures ?? []).filter(capture =>
        matchesCaptureScope(scope, capture)
      ),
    [reflectionsQuery.data?.captures, scope]
  );
  const projectEvents = useMemo(
    () =>
      (auditQuery.data?.events ?? []).filter(
        event => isAll || !event.project_id || selectedProjects.includes(event.project_id)
      ),
    [auditQuery.data?.events, isAll, selectedProjects]
  );
  const projectSpaces = useMemo(
    () =>
      (spacesQuery.data?.spaces ?? []).filter(
        space =>
          isAll ||
          space.memory_scope !== 'project' ||
          (space.scope_key !== null && selectedProjects.includes(space.scope_key))
      ),
    [spacesQuery.data?.spaces, isAll, selectedProjects]
  );
  const events = useMemo(
    () => projectEvents.filter(event => matchesScope(scope, event.memory_scope)),
    [projectEvents, scope]
  );
  const spaces = useMemo(
    () => projectSpaces.filter(space => matchesScope(scope, space.memory_scope)),
    [projectSpaces, scope]
  );

  const recalls = events.filter(eventIsRecall);
  const agentAccess = events.filter(eventIsAgentAccess);
  const synthesisEvents = events.filter(event => event.action.includes('synthesis'));
  const isLoading = capturesQuery.isLoading && auditQuery.isLoading && spacesQuery.isLoading;
  const panelErrors = [
    capturesQuery.error,
    importsQuery.error,
    reflectionsQuery.error,
    auditQuery.error,
    spacesQuery.error,
  ].filter(Boolean);

  if (isLoading) {
    return <MemoryHomeSkeleton />;
  }

  const agentReaders = spaces.reduce((acc, space) => acc + space.members.length, 0);
  const projectChip = isAll
    ? 'All Projects'
    : `${selectedProjects.length} selected project${selectedProjects.length === 1 ? '' : 's'}`;
  const scopeChip = scope === 'all' ? projectChip : `${projectChip} · ${scope}`;

  return (
    <div className="space-y-4">
      <MemoryHero
        captureCount={captures.length}
        unlinkedCount={captures.filter(capture => !capture.entity_id).length}
        recallCount={recalls.length}
        agentReaders={agentReaders}
        scopeChip={scopeChip}
      />

      {!explainerDismissed && <MemoryExplainer onDismiss={dismissExplainer} />}

      {panelErrors.length > 0 && (
        <div className="flex items-start gap-2 rounded-lg bg-fill-yellow px-4 py-3 text-sm text-fill-ink">
          <WarningCircle width={16} height={16} className="mt-0.5 shrink-0" />
          <span>Some memory panels are unavailable from the current role or backend state.</span>
        </div>
      )}

      <div className="grid gap-3 md:grid-cols-3">
        <PrimaryActionTile
          href="/memory/synthesize"
          icon={FileText}
          label="Synthesize"
          description="Draft a source-grounded artifact from authorized memory"
          tone="purple"
          badge="NEW"
        />
        <PrimaryActionTile
          href="/memory/imports"
          icon={Upload}
          label="Import Sources"
          description="Ingest a mailbox or archive into private memory"
          tone="cyan"
        />
        <PrimaryActionTile
          href="/memory/captures"
          icon={FileText}
          label="Inspect Captures"
          description="Explore saved content or make an optional correction"
          tone="cyan"
        />
      </div>

      <div className="flex items-center justify-between gap-3">
        <MemoryScopeSwitcher
          value={scope}
          onChange={setScope}
          counts={scopeCounts(capturesQuery.data?.captures ?? [], projectEvents, projectSpaces)}
        />
      </div>

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.5fr)_minmax(320px,1fr)]">
        <div className="space-y-4">
          <Panel
            title="Recent Captures"
            icon={Database}
            iconTone="cyan"
            count={captures.length}
            action={
              captures.length > 6 && (
                <Link
                  href="/memory/captures"
                  className="rounded text-xs font-medium text-sc-cyan transition-colors duration-200 hover:text-sc-cyan/80"
                >
                  View all →
                </Link>
              )
            }
          >
            <CaptureRows captures={captures.slice(0, 6)} emptyLabel="No captures in this scope" />
          </Panel>

          <div className="grid gap-4 lg:grid-cols-2">
            <Panel title="Recent Imports" icon={Upload} iconTone="cyan" count={imports.length}>
              <CaptureRows captures={imports.slice(0, 4)} emptyLabel="No source imports yet" />
            </Panel>
            <Panel
              title="Reflection Candidates"
              icon={LightBulb}
              iconTone="coral"
              count={reflections.length}
            >
              <CaptureRows
                captures={reflections.slice(0, 4)}
                emptyLabel="No reflection candidates in this view"
                linkToReview
              />
            </Panel>
          </div>
        </div>

        <div className="space-y-4">
          <MemoryActivityFeed events={events.slice(0, 8)} />
          <MemorySpacesPanel spaces={spaces} />
          <AgentAccessPanel events={agentAccess} spaces={spaces} />
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <MemoryActivityFeed
          events={recalls.slice(0, 5)}
          title="Recent Recalls"
          emptyLabel="No recall events in this scope"
        />
        <MemoryActivityFeed
          events={events.filter(event => event.action.includes('inspect')).slice(0, 5)}
          title="Inspections"
          emptyLabel="No source inspections yet"
        />
        <MemoryActivityFeed
          events={synthesisEvents.slice(0, 5)}
          title="Synthesis Activity"
          emptyLabel="No synthesis events yet"
        />
      </div>
    </div>
  );
}
