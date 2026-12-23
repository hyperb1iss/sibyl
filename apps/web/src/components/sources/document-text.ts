/** A page's text without its own title at the top, which the heading above it already says. */
export function withoutTitle(content: string, title: string): string {
  const [, heading] = /^\s*#\s+(.+?)\s*#*\s*(?:\n|$)/.exec(content) ?? [];
  if (!heading || plain(heading) !== plain(title)) return content;
  return content.replace(/^\s*#\s+.+(?:\n|$)/, '').trimStart();
}

/** Headings as they read on the page: no markdown, no case. */
export function plain(text: string): string {
  return text
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/[*_`#]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
    .toLowerCase();
}
