// First match wins: Edge and Opera also say Chrome, and Chrome also says Safari.
const BROWSERS: [RegExp, string][] = [
  [/\bEdg(A|iOS)?\//, 'Edge'],
  [/\bOPR\//, 'Opera'],
  [/\b(Firefox|FxiOS)\//, 'Firefox'],
  [/\bHeadlessChrome\//, 'automated Chrome'],
  [/\b(Chrome|CriOS)\//, 'Chrome'],
  [/\bSafari\//, 'Safari'],
];

const SYSTEMS: [RegExp, string][] = [
  [/iPhone/, 'iPhone'],
  [/iPad/, 'iPad'],
  [/Android/, 'Android'],
  [/CrOS/, 'a Chromebook'],
  [/Windows/, 'Windows'],
  [/Mac OS X|Macintosh/, 'a Mac'],
  [/Linux|X11/, 'Linux'],
];

const find = (list: [RegExp, string][], userAgent: string) =>
  list.find(([pattern]) => pattern.test(userAgent))?.[1];

/** "Chrome on a Mac" from a browser's user agent, or the program's own name when it is not one. */
export function deviceName(userAgent: string | null): string {
  const text = userAgent?.trim();
  if (!text) return 'unknown device';
  const browser = find(BROWSERS, text);
  const system = find(SYSTEMS, text);
  if (browser) return system ? `${browser} on ${system}` : browser;
  const program = text.split(/[/\s]/)[0];
  if (program === 'Mozilla') return system ? `a browser on ${system}` : 'a browser';
  return program;
}
