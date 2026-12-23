/** URL value that asks for every project on purpose: `?projects=all`. */
export const ALL_PROJECTS_PARAM = 'all';

/** The project IDs a `projects` parameter names. Every project, or none given, is an empty list. */
export function projectIdsFrom(param: string | null | undefined): string[] {
  if (!param || param === ALL_PROJECTS_PARAM) return [];
  return param.split(',').filter(Boolean);
}
