import { APP_CONFIG } from '@/lib/constants/app';

/**
 * The Sibyl logo: an S folded from one hexagon, and the word it starts.
 *
 * Drawn on a 206-unit cap height. The roof and floor run slightly under the
 * strip so no hairline shows along the folds. The standalone files for docs
 * and other sites live in docs/public/brand; keep both in step.
 */
const ROOF =
  'M98.56 1.96A14.74 14.74 0 0 0 83.82 1.96L19.16 39.29L18.41 40.59L60.34 64.82L61.09 63.52L91.19 46.15L160.27 86.02A14.74 14.74 0 0 0 182.38 73.25L182.38 58.86A14.74 14.74 0 0 0 175.01 46.1Z';
const FLOOR =
  'M83.82 204.04A14.74 14.74 0 0 0 98.56 204.04L163.22 166.71L163.97 165.41L122.04 141.18L121.29 142.48L91.19 159.85L22.11 119.98A14.74 14.74 0 0 0 0 132.75L0 147.14A14.74 14.74 0 0 0 7.37 159.9Z';
const STRIP =
  'M19.16 39.29L7.37 46.1A14.74 14.74 0 0 0 0 58.86L0 63.95A14.74 14.74 0 0 0 7.37 76.72L163.22 166.71L175.01 159.9A14.74 14.74 0 0 0 182.38 147.14L182.38 142.05A14.74 14.74 0 0 0 175.01 129.28Z';
const LETTERS = [
  'M228.9 0.62A4.92 4.92 0 0 0 224 0.68L204.74 11.8A4.92 4.92 0 0 0 202.34 16.07L202.34 38.32A4.92 4.92 0 0 0 204.84 42.53L224.1 53.65A4.92 4.92 0 0 0 229 53.59L248.26 42.47A4.92 4.92 0 0 0 250.66 38.2L250.66 15.96A4.92 4.92 0 0 0 248.16 11.74Z',
  'M211 66h31a7 7 0 0 1 7 7v126a7 7 0 0 1 -7 7h-31a7 7 0 0 1 -7 -7v-126a7 7 0 0 1 7 -7Z',
  'M278 0L309 0A7 7 0 0 1 316 7L316 49A7 7 0 0 0 323 56L355.5 56A66.5 66.5 0 0 1 422 122.5L422 139.5A66.5 66.5 0 0 1 355.5 206L337.5 206A66.5 66.5 0 0 1 271 139.5L271 7A7 7 0 0 1 278 0ZM337.5 101A21.5 21.5 0 0 0 316 122.5L316 139.5A21.5 21.5 0 0 0 337.5 161L355.5 161A21.5 21.5 0 0 0 377 139.5L377 122.5A21.5 21.5 0 0 0 355.5 101Z',
  'M451 56L482 56A7 7 0 0 1 489 63L489 139.5A21.5 21.5 0 0 0 510.5 161L543 161A7 7 0 0 0 550 154L550 63A7 7 0 0 1 557 56L588 56A7 7 0 0 1 595 63L595 203.5A66.5 66.5 0 0 1 528.5 270L475.75 270A7 7 0 0 1 468.75 263L468.75 232A7 7 0 0 1 475.75 225L540.5 225A9.5 9.5 0 0 0 540.5 206L510.5 206A66.5 66.5 0 0 1 444 139.5L444 63A7 7 0 0 1 451 56Z',
  'M624 0h31a7 7 0 0 1 7 7v192a7 7 0 0 1 -7 7h-31a7 7 0 0 1 -7 -7v-192a7 7 0 0 1 7 -7Z',
];

interface LogoProps {
  /** Size it by height; the width follows. */
  className?: string;
  /** Play the fold once when the logo appears. */
  unfold?: boolean;
}

function Fold() {
  return (
    <>
      <path d={ROOF} className="logo-roof" />
      <path d={FLOOR} className="logo-floor" />
      <path d={STRIP} className="logo-strip" />
    </>
  );
}

/** The S on its own: app icon, collapsed sidebar, small headers. */
export function SibylMark({ className = 'h-8', unfold = false }: LogoProps) {
  return (
    <svg
      viewBox="0 0 182.38 206"
      role="img"
      aria-label="Sibyl"
      className={`block w-auto shrink-0 ${unfold ? 'logo-unfold' : ''} ${className}`}
    >
      <Fold />
    </svg>
  );
}

/** The full wordmark. */
export function SibylLogo({ className = 'h-10', unfold = false }: LogoProps) {
  return (
    <svg
      viewBox="0 0 662 270"
      role="img"
      aria-label="Sibyl"
      className={`block w-auto shrink-0 ${unfold ? 'logo-unfold' : ''} ${className}`}
    >
      <Fold />
      {LETTERS.map(letter => (
        <path key={letter} d={letter} className="logo-letter" />
      ))}
    </svg>
  );
}

/** The wordmark with the line it stands for. Sign-in, setup, first impressions. */
export function SibylLockup({ className = '' }: { className?: string }) {
  return (
    <div className={`flex flex-col items-center gap-4 ${className}`}>
      <SibylLogo unfold className="h-24" />
      <p className="font-widest text-lg font-semibold text-sc-fg-primary">{APP_CONFIG.TAGLINE}</p>
    </div>
  );
}
