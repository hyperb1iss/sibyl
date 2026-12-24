'use client';

import { useMemo, useState } from 'react';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
import {
  isTeamActivityAccessDenied,
  type TeamActivityPerson,
  type TeamActivityWindow,
} from '@/lib/api/activity';
import type { NetFeedResponse, NetPresenceResponse } from '@/lib/api/net';
import { isTeamActivityWindow, TEAM_ACTIVITY_WINDOW_CONFIG } from '@/lib/constants/activity';
import type { TeamActivityResult } from '@/lib/hooks/activity';
import { ActivityFeed } from './activity-feed';
import { DidMarks } from './did-marks';
import { PeopleGrid } from './people-grid';
import { PersonCard, QuietPerson } from './person-card';
import { roomFor, roomHeadline, teamDid } from './team-format';
import { TeamBodySkeleton, TeamFeedSkeleton } from './team-skeleton';
import { WindowSwitcher } from './window-switcher';

/** People on screen before "show all". */
const PEOPLE_SHOWN = 12;

export interface TeamActivityViewProps {
  activityWindow: TeamActivityWindow;
  onWindowChange: (window: TeamActivityWindow) => void;
  /** Project names by id, archived projects included. */
  projectNames: Record<string, string>;
  /** The app-wide project selection; empty means every project. */
  selectedProjectIds: string[];
  onSelectAllProjects: () => void;
  activity: Pick<
    TeamActivityResult,
    'data' | 'isLoading' | 'isPlaceholderData' | 'isError' | 'refetch'
  > & { error?: Error | null };
  /** The member the feed is narrowed to, if any. */
  personId: string | null;
  onPersonChange: (userId: string | null) => void;
  currentUserId?: string;
  /** Members' inboxes by user id; empty until the directory loads. */
  inboxes?: Map<string, string>;
  /** Who is listening right now; null until it loads. */
  presence?: NetPresenceResponse | null;
  /** The newest messages across the organization. */
  messages?: Pick<NetFeedResponse, 'messages' | 'more'>;
  /** Pins relative times in the feed, for stories and tests. */
  now?: number;
}

const NOBODY: TeamActivityPerson[] = [];

/**
 * The People page body: who is around with which agents, then what they did,
 * newest first. Data comes in through props so the page, stories and tests
 * share one renderer.
 */
export function TeamActivityView({
  activityWindow,
  onWindowChange,
  projectNames,
  selectedProjectIds,
  onSelectAllProjects,
  activity,
  personId,
  onPersonChange,
  currentUserId,
  inboxes,
  presence = null,
  messages,
  now,
}: TeamActivityViewProps) {
  const [showAll, setShowAll] = useState(false);
  const { data, isLoading, isPlaceholderData, isError, refetch } = activity;
  // A refusal is not an outage: the viewer asked for a project they cannot read.
  const accessDenied = isError && isTeamActivityAccessDenied(activity.error);

  // Describe the window the data on screen covers, which trails the switcher
  // while a new window loads.
  const shownWindow =
    data && isTeamActivityWindow(data.window.label) ? data.window.label : activityWindow;
  const windowPhrase = TEAM_ACTIVITY_WINDOW_CONFIG[shownWindow].phrase;

  const people = data?.people ?? NOBODY;
  const since = data?.window.since;
  const peopleById = useMemo(
    () => new Map(people.map(person => [person.user_id, person])),
    [people]
  );
  // The projects the data on screen covers, which trail the picker as well.
  const shownProjects = useMemo(
    () => data?.project_ids ?? (data?.project_id ? [data.project_id] : []),
    [data]
  );
  const room = useMemo(
    () => (since ? roomFor(people, presence, messages, since, shownProjects) : null),
    [people, presence, messages, since, shownProjects]
  );

  const person = personId ? peopleById.get(personId) : undefined;
  // Until the server answers for this person, narrow the team feed already on
  // screen, so the click lands instantly.
  const personScoped = person !== undefined && data?.actor_id === person.user_id;
  const recent = data?.recent;
  const feedItems = useMemo(
    () => (person ? recent?.filter(item => item.actor_id === person.user_id) : recent) ?? [],
    [person, recent]
  );

  // The people only go stale when the window or projects change; a person
  // switch reloads the feed alone.
  const peopleStale =
    isPlaceholderData &&
    (shownWindow !== activityWindow ||
      [...shownProjects].sort().join(',') !== [...selectedProjectIds].sort().join(','));

  const did = teamDid(people);
  const togglePerson = (userId: string) => onPersonChange(personId === userId ? null : userId);
  const sponsorName = (member: TeamActivityPerson) =>
    member.sponsor_user_id ? peopleById.get(member.sponsor_user_id)?.name : undefined;

  return (
    <div>
      <header className="mb-12 flex flex-wrap items-end justify-between gap-x-10 gap-y-7">
        <div className="min-w-0 flex-[1_1_30rem]">
          <h1 className="text-display">{room ? roomHeadline(room) : 'your team.'}</h1>
          {room && (
            <div className="mt-5 flex flex-wrap gap-x-6 gap-y-1.5 text-lg text-sc-fg-muted">
              {room.listeningCount > 0 && (
                <p className="font-semibold text-sc-green">{room.listeningCount} listening now</p>
              )}
              {did.length > 0 ? (
                <DidMarks parts={did} label={`Done in ${windowPhrase}`} />
              ) : (
                <p>Nothing saved or finished in {windowPhrase}.</p>
              )}
            </div>
          )}
        </div>
        <WindowSwitcher value={activityWindow} onChange={onWindowChange} />
      </header>

      {isError && data && (
        <div
          role="alert"
          className="mb-8 flex flex-wrap items-center justify-between gap-x-8 gap-y-3 bg-fill-yellow px-6.5 py-4 text-lg font-semibold text-fill-ink"
        >
          {accessDenied
            ? "You can't see one of the selected projects, so this is the last answer."
            : "That didn't refresh, so this is the last answer."}
          {accessDenied ? (
            <Button variant="secondary" onClick={onSelectAllProjects}>
              show every project
            </Button>
          ) : (
            <Button variant="secondary" onClick={refetch}>
              try again
            </Button>
          )}
        </div>
      )}

      {!data && accessDenied ? (
        <ErrorState
          title="you can't see one of these projects."
          message="This page only covers projects you can read. Pick ones you belong to, or show every project you can see."
          action={<Button onClick={onSelectAllProjects}>show every project</Button>}
        />
      ) : !data && isError ? (
        <ErrorState
          title="your team didn't load."
          message="The server didn't answer. Try again in a moment."
          action={
            <div className="flex flex-wrap justify-center gap-1">
              <Button onClick={refetch}>try again</Button>
              {/* A failed request for one member must not strand the page on them */}
              {personId && (
                <Button variant="secondary" onClick={() => onPersonChange(null)}>
                  show everyone
                </Button>
              )}
            </div>
          }
        />
      ) : !data || !room || isLoading ? (
        <output aria-busy="true" aria-label="Loading team activity" className="block">
          <TeamBodySkeleton />
        </output>
      ) : (
        <>
          <section
            aria-labelledby="team-people-heading"
            aria-busy={peopleStale || undefined}
            className={peopleStale ? 'opacity-60' : ''}
          >
            <h2 id="team-people-heading" className="sr-only">
              people
            </h2>
            {room.around.length > 0 && (
              <PeopleGrid>
                {room.around
                  .filter(
                    ({ person: member }, index) =>
                      showAll || index < PEOPLE_SHOWN || member.user_id === personId
                  )
                  .map(entry => (
                    <PersonCard
                      key={entry.person.user_id}
                      entry={entry}
                      selected={entry.person.user_id === personId}
                      isYou={entry.person.user_id === currentUserId}
                      onToggle={togglePerson}
                      inbox={inboxes?.get(entry.person.user_id)}
                      sponsorName={sponsorName(entry.person)}
                    />
                  ))}
              </PeopleGrid>
            )}
            {room.around.length > PEOPLE_SHOWN && (
              <button
                type="button"
                aria-expanded={showAll}
                onClick={() => setShowAll(value => !value)}
                className="mt-1 min-h-14 w-full bg-sc-bg-elevated px-7 text-left text-lg font-semibold transition-colors duration-100 hover:bg-sc-bg-surface"
              >
                {showAll ? 'show fewer' : `show all ${room.around.length} people`}
              </button>
            )}
            {room.quiet.length > 0 && (
              <div className={room.around.length > 0 ? 'mt-8' : ''}>
                <h3 className="mb-3 text-xl">quiet in {windowPhrase}</h3>
                <ul className="flex flex-wrap gap-1">
                  {room.quiet.map(entry => (
                    <QuietPerson
                      key={entry.person.user_id}
                      entry={entry}
                      selected={entry.person.user_id === personId}
                      isYou={entry.person.user_id === currentUserId}
                      onToggle={togglePerson}
                      inbox={inboxes?.get(entry.person.user_id)}
                      sponsorName={sponsorName(entry.person)}
                    />
                  ))}
                </ul>
              </div>
            )}
          </section>

          <div
            aria-busy={isPlaceholderData || undefined}
            className={`mt-16 ${isPlaceholderData ? 'opacity-60' : ''}`}
          >
            {!person && data.actor_id ? (
              // One member's answer standing in while the team's loads: never
              // pass it off as everyone's feed.
              <output aria-label="Loading the team feed" className="block">
                <TeamFeedSkeleton />
              </output>
            ) : (
              <ActivityFeed
                items={feedItems}
                people={peopleById}
                projectNames={projectNames}
                scopedProjectId={
                  selectedProjectIds.length === 1 ? selectedProjectIds[0] : undefined
                }
                truncated={data.truncated}
                windowPhrase={windowPhrase}
                person={person}
                personScoped={personScoped}
                onClearPerson={() => onPersonChange(null)}
                now={now}
              />
            )}
          </div>
        </>
      )}
    </div>
  );
}
