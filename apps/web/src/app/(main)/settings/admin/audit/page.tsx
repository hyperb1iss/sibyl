'use client';

import { useMemo, useState } from 'react';
import { toast } from 'sonner';
import { RelativeTime } from '@/components/net/net-primitives';
import { ACTION_WORDS, actionWords, needsLook } from '@/components/settings/audit-words';
import {
  Disclosure,
  SettingsEmpty,
  SettingsField,
  SettingsPageHeader,
  SettingsProblem,
  SettingsRowsSkeleton,
} from '@/components/settings/primitives';
import { PersonAvatar } from '@/components/team/person-avatar';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { AdminAuditEvent, AdminAuditExportFormat, AdminAuditParams } from '@/lib/api';
import { api } from '@/lib/api';
import { formatDateTime } from '@/lib/constants/formatting';
import { useAdminAudit, useMe, useOrgMembers } from '@/lib/hooks';

const PAGE = 50;
// The most one download can hold.
const EXPORT_LIMIT = 5000;
const ANY = 'any';

const NO_FILTERS = { action: ANY, userId: ANY, resource: '', from: '', until: '' };

interface Person {
  name: string;
  avatarUrl: string | null;
}

function isoFromLocal(value: string): string | undefined {
  const date = new Date(value);
  return value && !Number.isNaN(date.getTime()) ? date.toISOString() : undefined;
}

function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

function Fact({ name, children }: { name: string; children: React.ReactNode }) {
  return (
    <div className="grid gap-x-6 sm:grid-cols-[7rem_1fr]">
      <dt className="text-sc-fg-muted">{name}</dt>
      <dd className="min-w-0 wrap-anywhere">{children}</dd>
    </div>
  );
}

function EventRow({ event, person }: { event: AdminAuditEvent; person?: Person }) {
  const [open, setOpen] = useState(false);
  const name = person?.name ?? (event.user_id ? 'someone' : 'Sibyl');
  const detailsId = `event-${event.id}`;
  return (
    <li className="bg-sc-bg-elevated">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={detailsId}
        onClick={() => setOpen(value => !value)}
        className="flex min-h-16 w-full items-center gap-4 px-5.5 py-3 text-left -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
      >
        <PersonAvatar
          name={name}
          seed={event.user_id ?? name}
          avatarUrl={person?.avatarUrl}
          muted={!person}
          className="self-center!"
        />
        <span className="min-w-0 flex-1 text-lg leading-snug wrap-anywhere">
          <span className="font-semibold">{name}</span>{' '}
          <span className={needsLook(event.action) ? 'font-semibold text-sc-yellow' : ''}>
            {actionWords(event.action)}
          </span>
        </span>
        {event.created_at && (
          <RelativeTime iso={event.created_at} className="shrink-0 text-sc-fg-muted" />
        )}
      </button>
      {open && (
        <dl id={detailsId} className="flex flex-col gap-2 px-5.5 pt-1 pb-5 sm:pl-17.5">
          <Fact name="when">
            {event.created_at ? formatDateTime(event.created_at) : 'not recorded'}
          </Fact>
          <Fact name="action">
            <code className="text-sm">{event.action}</code>
          </Fact>
          {event.user_id && (
            <Fact name="person">
              <code className="text-sm">{event.user_id}</code>
            </Fact>
          )}
          {event.resource && (
            <Fact name="done to">
              <code className="text-sm">{event.resource}</code>
            </Fact>
          )}
          {event.ip_address && <Fact name="address">{event.ip_address}</Fact>}
          {event.user_agent && <Fact name="program">{event.user_agent}</Fact>}
          {Object.keys(event.details).length > 0 && (
            <Fact name="more">
              <code className="text-sm whitespace-pre-wrap">
                {JSON.stringify(event.details, null, 1)}
              </code>
            </Fact>
          )}
        </dl>
      )}
    </li>
  );
}

function FilterSelect({
  label,
  value,
  anyLabel,
  options,
  onChange,
}: {
  label: string;
  value: string;
  anyLabel: string;
  options: { value: string; label: string }[];
  onChange: (value: string) => void;
}) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className="min-h-14 text-lg" aria-label={label}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ANY}>{anyLabel}</SelectItem>
        {options.map(option => (
          <SelectItem key={option.value} value={option.value}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** An exact value the menus may not list. It applies on enter or on leaving the field. */
function ExactField({
  id,
  label,
  value,
  onChange,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
}) {
  const current = value === ANY ? '' : value;
  const [draft, setDraft] = useState(current);
  const [shown, setShown] = useState(current);
  if (shown !== current) {
    setShown(current);
    setDraft(current);
  }
  const apply = () => {
    if (draft.trim() !== current) onChange(draft.trim() || ANY);
  };

  return (
    <SettingsField label={label} htmlFor={id}>
      <Input
        id={id}
        value={draft}
        onChange={event => setDraft(event.target.value)}
        onBlur={apply}
        onKeyDown={event => event.key === 'Enter' && apply()}
        autoComplete="off"
        spellCheck={false}
      />
    </SettingsField>
  );
}

export default function AuditPage() {
  const [filters, setFilters] = useState(NO_FILTERS);
  const [offset, setOffset] = useState(0);
  const [exporting, setExporting] = useState<AdminAuditExportFormat | null>(null);
  const { data: me } = useMe();
  const { data: members } = useOrgMembers(me?.organization?.slug ?? '');

  const params = useMemo<AdminAuditParams>(
    () => ({
      action: filters.action === ANY ? undefined : filters.action,
      user_id: filters.userId === ANY ? undefined : filters.userId,
      resource: filters.resource.trim() || undefined,
      start_time: isoFromLocal(filters.from),
      end_time: isoFromLocal(filters.until),
      limit: PAGE,
      offset,
    }),
    [filters, offset]
  );
  const { data, isLoading, isFetching, error, refetch } = useAdminAudit(params);
  const events = data?.events ?? [];
  const total = data?.total ?? 0;
  const filtered = Object.entries(NO_FILTERS).some(
    ([key, value]) => filters[key as keyof typeof NO_FILTERS] !== value
  );

  const people = useMemo(
    () =>
      new Map<string, Person>(
        (members?.members ?? []).map(({ user }) => [
          user.id,
          { name: user.name || user.email || 'someone', avatarUrl: user.avatar_url },
        ])
      ),
    [members]
  );
  // Someone who has left the organization can still be picked while their events are listed.
  const strangers = [filters.userId, ...events.map(event => event.user_id)].filter(
    (id): id is string => !!id && id !== ANY && !people.has(id)
  );
  const peopleOptions = [
    ...[...people].map(([value, person]) => ({ value, label: person.name })),
    ...[...new Set(strangers)].map(value => ({ value, label: `someone (${value.slice(0, 8)})` })),
  ];
  const actionOptions = [
    ...new Set([
      ...Object.keys(ACTION_WORDS),
      ...events.map(event => event.action),
      ...(filters.action === ANY ? [] : [filters.action]),
    ]),
  ].map(value => ({ value, label: actionWords(value) }));

  const change = (changes: Partial<typeof NO_FILTERS>) => {
    setFilters(current => ({ ...current, ...changes }));
    setOffset(0);
  };

  const download = async (format: AdminAuditExportFormat) => {
    try {
      setExporting(format);
      const blob = await api.admin.audit.export({
        ...params,
        limit: EXPORT_LIMIT,
        offset: undefined,
        format,
      });
      saveBlob(blob, `sibyl-audit.${format}`);
    } catch {
      toast.error(`Couldn't download the ${format.toUpperCase()}`);
    } finally {
      setExporting(null);
    }
  };

  return (
    <>
      <SettingsPageHeader
        title="audit log"
        actions={
          <>
            <Button variant="secondary" onClick={() => refetch()} disabled={isFetching}>
              refresh
            </Button>
            {(['csv', 'json'] as const).map(format => (
              <Button
                key={format}
                variant="secondary"
                loading={exporting === format}
                onClick={() => download(format)}
              >
                download {format.toUpperCase()}
              </Button>
            ))}
          </>
        }
      />

      <div className="mb-8 flex flex-col gap-1">
        <div className="grid gap-1 sm:grid-cols-2">
          <FilterSelect
            label="Person"
            value={filters.userId}
            anyLabel="anyone"
            options={peopleOptions}
            onChange={userId => change({ userId })}
          />
          <FilterSelect
            label="Action"
            value={filters.action}
            anyLabel="did anything"
            options={actionOptions}
            onChange={action => change({ action })}
          />
        </div>
        <Disclosure label="more filters">
          <div className="grid gap-5 bg-sc-bg-elevated px-5.5 py-6 sm:grid-cols-3">
            <SettingsField label="from" htmlFor="audit-from">
              <Input
                id="audit-from"
                type="datetime-local"
                value={filters.from}
                onChange={event => change({ from: event.target.value })}
              />
            </SettingsField>
            <SettingsField label="until" htmlFor="audit-until">
              <Input
                id="audit-until"
                type="datetime-local"
                value={filters.until}
                onChange={event => change({ until: event.target.value })}
              />
            </SettingsField>
            <SettingsField label="done to" htmlFor="audit-resource">
              <Input
                id="audit-resource"
                value={filters.resource}
                onChange={event => change({ resource: event.target.value })}
                placeholder="project or source ID"
              />
            </SettingsField>
            <ExactField
              id="audit-user"
              label="person ID"
              value={filters.userId}
              onChange={userId => change({ userId })}
            />
            <ExactField
              id="audit-action"
              label="action name"
              value={filters.action}
              onChange={action => change({ action })}
            />
          </div>
        </Disclosure>
      </div>

      {(filtered || total > PAGE) && !isLoading && !error && (
        <div className="mb-3 flex min-h-11 flex-wrap items-center justify-between gap-x-8 text-lg">
          <p aria-live="polite" className="font-semibold">
            {total.toLocaleString('en-US')} {total === 1 ? 'event' : 'events'}
          </p>
          {filtered && (
            <Button
              variant="ghost"
              onClick={() => {
                setFilters(NO_FILTERS);
                setOffset(0);
              }}
            >
              clear filters
            </Button>
          )}
        </div>
      )}

      {isLoading ? (
        <SettingsRowsSkeleton rows={8} />
      ) : error ? (
        <SettingsProblem
          action={
            <Button variant="secondary" onClick={() => refetch()}>
              try again
            </Button>
          }
        >
          The audit log didn't load.
        </SettingsProblem>
      ) : events.length === 0 ? (
        <SettingsEmpty>
          {filtered ? 'Nothing matches those filters.' : 'Nothing recorded yet.'}
        </SettingsEmpty>
      ) : (
        <ul className="flex flex-col gap-1">
          {events.map(event => (
            <EventRow key={event.id} event={event} person={people.get(event.user_id ?? '')} />
          ))}
        </ul>
      )}

      {(offset > 0 || data?.has_more) && (
        <div className="mt-6 flex items-center justify-between gap-4">
          <Button
            variant="secondary"
            disabled={offset === 0}
            onClick={() => setOffset(Math.max(0, offset - PAGE))}
          >
            newer
          </Button>
          <span className="text-sc-fg-muted">
            {(offset + 1).toLocaleString('en-US')} to{' '}
            {(offset + events.length).toLocaleString('en-US')}
          </span>
          <Button
            variant="secondary"
            disabled={!data?.has_more}
            onClick={() => setOffset(offset + PAGE)}
          >
            older
          </Button>
        </div>
      )}
    </>
  );
}
