import type { GraphMap } from '@/lib/api/graph';

const DAY = 24 * 60 * 60;
/** Noon on Monday, March 2, 2026. */
export const FIRST_DAY = Date.UTC(2026, 2, 2, 12) / 1000;

interface Thing {
  name: string;
  kind: string;
  project?: string;
  person?: string;
  day?: number;
  recalled?: number;
  links?: string[];
}

/** A map answer from a list of things, each linked to others by name. */
export function mapOf(things: Thing[]): GraphMap {
  const listed = (values: (string | undefined)[]) => [
    ...new Set(values.filter(value => value !== undefined)),
  ];
  const kinds = listed(things.map(({ kind }) => kind));
  const projects = listed(things.map(({ project }) => project));
  const people = listed(things.map(({ person }) => person));
  const names = things.map(({ name }) => name);
  const at = (list: string[], value: string | undefined) =>
    value === undefined ? -1 : list.indexOf(value);
  return {
    ids: names.map(name => `id:${name}`),
    names,
    kinds,
    kind: things.map(({ kind }) => at(kinds, kind)),
    projects: projects.map(name => ({ id: `project:${name}`, name })),
    project: things.map(({ project }) => at(projects, project)),
    people: people.map(name => ({ id: `person:${name}`, name })),
    person: things.map(({ person }) => at(people, person)),
    born: things.map(({ day = 0 }) => FIRST_DAY + day * DAY),
    recalled: things.map(({ recalled = 0 }) => recalled),
    links: things.flatMap(({ links = [] }, from) => links.flatMap(to => [from, names.indexOf(to)])),
  };
}

/** `count` things of one kind in one project, a day apart. */
export const many = (count: number, kind: string, project?: string): Thing[] =>
  Array.from({ length: count }, (_, day) => ({
    name: `${project ?? 'loose'} ${kind} ${day}`,
    kind,
    project,
    day,
  }));
