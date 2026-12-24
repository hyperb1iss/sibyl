import { countOfKind, pluralKind } from '@/components/entities/kinds';
import { countOf } from '@/components/home/home-format';
import type { HiveView } from './hive/hive';
import type { Grouping, HiveData } from './hive/hive-data';

interface MapWords {
  headline: string;
  line: string;
}

const DAY_FORMAT = { month: 'long', day: 'numeric' } as const;

/** "march 8", and the year too when it is not this one. */
export function dayWords(ms: number, now = Date.now(), timeZone?: string): string {
  const date = new Date(ms);
  const isThisYear = date.getFullYear() === new Date(now).getFullYear();
  return date
    .toLocaleDateString('en-US', {
      ...DAY_FORMAT,
      ...(isThisYear ? {} : { year: 'numeric' }),
      ...(timeZone ? { timeZone } : {}),
    })
    .toLowerCase();
}

/** A week is named by its first day, which is a date and not a moment. */
export const weekWords = (day: string) => `week of ${dayWords(Date.parse(day), Date.now(), 'UTC')}`;

/** "Orders, Billing and Shared". */
function listWords(names: string[]): string {
  return names.length < 2
    ? names.join('')
    : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}

interface MapState {
  data: HiveData;
  view: HiveView;
  grouping: Grouping;
  /** How many cells are on the map. */
  shown: number;
  term: string;
  /** The projects picked at the top of the page. */
  projects: string[];
  /** Kinds picked, and how many cells all of that comes to. */
  kinds: ReadonlySet<string>;
  matches: number;
}

/** What the page says first: always something true about what is on the map. */
export function mapWords(state: MapState): MapWords {
  const { data, view, grouping, shown, projects, kinds, matches } = state;
  if (view.replay) {
    return {
      headline: `${countOf(view.replay.count, 'thing')}.`,
      line: dayWords(view.replay.date),
    };
  }
  const term = state.term.trim();
  const [only] = kinds;
  const found = kinds.size === 1 ? countOfKind(only, matches) : countOf(matches, 'thing');
  if (term) {
    return matches === 0
      ? {
          headline: `nothing called ${term}.`,
          line: 'Only names are on the map. Search reads everything.',
        }
      : { headline: `${found} called ${term}.`, line: '' };
  }
  const places = data.projects.filter(({ id }) => projects.includes(id)).map(({ name }) => name);
  if (kinds.size > 0 || projects.length > 1) {
    const parts = [
      kinds.size > 1 ? listWords([...kinds].map(pluralKind)) : '',
      places.length > 1 ? `in ${listWords(places)}` : '',
    ];
    return { headline: `${found}.`, line: parts.filter(Boolean).join(' ') };
  }
  if (view.focused) {
    const { territory, ties } = view.focused;
    const near =
      grouping === 'week'
        ? []
        : ties
            .filter(({ id }) => id)
            .slice(0, 3)
            .map(({ name }) => name);
    const count = countOf(territory.count, 'thing');
    return {
      headline: `${grouping === 'week' ? weekWords(territory.id) : territory.name}.`,
      line: near.length > 0 ? `${count}, tied most to ${listWords(near)}` : count,
    };
  }
  return { headline: `${countOf(shown, 'thing')}.`, line: wholeLine(data, grouping) };
}

function wholeLine(data: HiveData, grouping: Grouping): string {
  if (grouping === 'project') return `${countOf(data.projects.length - 1, 'project')}, one hive`;
  if (grouping === 'kind') return 'by what they are';
  if (grouping === 'person') return 'by who saved them';
  const first = data.born.reduce((least, born) => Math.min(least, born), Number.POSITIVE_INFINITY);
  return `week by week since ${dayWords(first)}`;
}
