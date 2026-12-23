import type { SourceAdapter } from '@/lib/api/memory';

export interface ImportKind {
  name: string;
  title: string;
  text: string;
  fill: string;
  /** What its place looks like, for the empty field. */
  example: string;
  /** Read over the network instead of from the import folder. */
  remote?: boolean;
}

const FOLDER = '/srv/sibyl/source-imports';

const KINDS: ImportKind[] = [
  {
    name: 'mbox',
    title: 'a mail archive',
    text: 'One .mbox file, the way most mail apps export.',
    fill: 'bg-fill-amber',
    example: `${FOLDER}/support.mbox`,
  },
  {
    name: 'maildir',
    title: 'a mail folder',
    text: 'A Maildir, with one file for each message.',
    fill: 'bg-fill-amber',
    example: `${FOLDER}/maildir`,
  },
  {
    name: 'imap',
    title: 'a live mailbox',
    text: 'Read over IMAP, without changing anything in it.',
    fill: 'bg-fill-amber',
    example: 'imaps://mail.example.com/INBOX',
    remote: true,
  },
  {
    name: 'claude_code_jsonl',
    title: 'a Claude Code session',
    text: 'The .jsonl transcript it keeps.',
    fill: 'bg-fill-violet',
    example: `${FOLDER}/session.jsonl`,
  },
  {
    name: 'codex_jsonl',
    title: 'a Codex session',
    text: 'The .jsonl transcript it keeps.',
    fill: 'bg-fill-violet',
    example: `${FOLDER}/rollout.jsonl`,
  },
  {
    name: 'document_file',
    title: 'a document',
    text: 'One file, like a PDF or a page of notes.',
    fill: 'bg-fill-sky',
    example: `${FOLDER}/handbook.pdf`,
  },
  {
    name: 'document_folder',
    title: 'a folder of documents',
    text: 'Every document inside it.',
    fill: 'bg-fill-sky',
    example: `${FOLDER}/handbook`,
  },
];

// Web pages and pasted text have no file to point at, so this form cannot send them.
const NOT_HERE = new Set(['document_url', 'document_text']);

/** The kinds of import this server offers, in the order people reach for them. */
export function importKinds(adapters: SourceAdapter[]): ImportKind[] {
  const offered = new Map(adapters.map(adapter => [adapter.name, adapter]));
  const known = new Set(KINDS.map(({ name }) => name));
  return [
    ...KINDS.filter(({ name }) => offered.has(name)),
    ...adapters
      .filter(({ name }) => !known.has(name) && !NOT_HERE.has(name))
      .map(adapter => ({
        name: adapter.name,
        title: adapter.display_name,
        text: '',
        fill: 'bg-fill-lilac',
        example: FOLDER,
      })),
  ];
}

/** What a kind of import is called, for one that is already running. */
export function importTitle(name: string): string {
  return KINDS.find(kind => kind.name === name)?.title ?? name.replace(/_/g, ' ');
}

const REFUSALS: [code: string, sentence: string][] = [
  [
    'source_import_path_denied',
    "That isn't in the import folder. Move it there, then give its new path.",
  ],
  ['unsupported_source_import_uri', 'Give the path to a file or folder, not a link.'],
  [
    'must_not_include_password',
    "Leave the password out of the address. It isn't kept safely there.",
  ],
  ['must_use_tls', 'Use an address that starts with imaps://.'],
  ['must_include_host', 'The address needs the name of the mail server.'],
  ['scope_not_enabled', "You can't save there yet. Pick someone else to read it."],
  ['unverified_membership', "You aren't on that project or team."],
];

/** Why an import could not start, in words, from the error the server sent. */
export function refusalFor(error: unknown): string {
  const message = error instanceof Error ? error.message : '';
  return (
    REFUSALS.find(([code]) => message.includes(code))?.[1] ??
    "That didn't start. Check the path, then try again."
  );
}
