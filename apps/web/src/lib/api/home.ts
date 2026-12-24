import { fetchApi } from './transport';
import type { TaskStatus } from './work-items';

interface HomeSectionBase {
  title: string;
  width: 'full' | 'half';
  why: 'they_asked' | 'sent_to_them' | 'their_task' | 'they_take_part' | 'new_to_them' | 'team';
}

/** One part of a home page: what to show, never what it says. */
export type HomeSection = HomeSectionBase &
  (
    | { part: 'inbox' }
    | { part: 'tasks'; whose: 'theirs' | 'team'; status: TaskStatus[]; project: string | null }
    | { part: 'conversation'; channel: string; thread: string }
    | { part: 'memories'; project: string | null; kinds: string[]; about: string | null }
    | { part: 'work'; project: string | null }
    | { part: 'team' }
  );

export interface HomeResponse {
  /** Null while Sibyl has not laid this home out. */
  layout: { sections: HomeSection[] } | null;
  wishes: string[];
  made_at: string | null;
}

export const homeApi = {
  read: () => fetchApi<HomeResponse>('/home'),
  /** Brings the home up to date. It can take as long as a language model takes to answer. */
  layOut: (change: { wish?: string; forget?: string } = {}) =>
    fetchApi<HomeResponse>('/home', { method: 'POST', body: JSON.stringify(change) }),
};
