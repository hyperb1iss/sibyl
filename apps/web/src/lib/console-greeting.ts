import { APP_CONFIG } from './constants/app';

const HEX = 'color: #e135ff; font-size: 20px;';
const NAME = 'font-size: 16px; font-weight: 800;';
const PLAIN = 'font-size: 16px; font-weight: 400;';

/** Says hello to whoever opened the browser console. */
export function printConsoleGreeting(): void {
  if (typeof window === 'undefined') return;

  console.log(
    `%c⬢ %cSibyl %c${APP_CONFIG.TAGLINE}, v${APP_CONFIG.VERSION}\n${APP_CONFIG.GITHUB_URL}`,
    HEX,
    NAME,
    PLAIN
  );
}
