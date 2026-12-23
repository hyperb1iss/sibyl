import type { CSSProperties } from 'react';
import { SibylMark } from '@/components/brand/sibyl-logo';
import { hexCorners, toPoints } from '@/lib/hex';

const RADIUS = 100;
const GAP = 1.8;
const CELL = toPoints(hexCorners(RADIUS - GAP));
const MARK_HEIGHT = 2 * RADIUS - 6;

// Column and row of each cell on a hexagonal grid with the logo at 0,0. The
// nearest come first, because setup lights them in this order.
const CELLS: [column: number, row: number, fill: string][] = [
  [1, 0, 'fill-fill-cyan'],
  [1, -1, 'fill-fill-violet'],
  [0, 1, 'fill-fill-coral'],
  [0, -1, 'fill-fill-cyan'],
  [1, 1, 'fill-fill-amber'],
  [2, -1, 'fill-fill-coral'],
  [0, 2, 'fill-fill-violet'],
  [2, 0, 'fill-fill-violet'],
  [1, -2, 'fill-fill-sky'],
  [2, -2, 'fill-fill-cyan'],
  [0, -2, 'fill-fill-coral'],
  [3, -2, 'fill-fill-violet'],
];

function place(column: number, row: number): string {
  const x = RADIUS * Math.sqrt(3) * (column + row / 2);
  return `translate(${x.toFixed(2)} ${row * RADIUS * 1.5})`;
}

/**
 * The logo as one cell of a honeycomb that runs off the top right corner:
 * many parts, one shape. The caller sizes it and pins it to that corner.
 */
export function Comb({
  lit = 1,
  mark = true,
  className = '',
}: {
  /** How much of it is filled in, from 0 to 1. */
  lit?: number;
  /** Leave the logo's own cell empty. */
  mark?: boolean;
  className?: string;
}) {
  const filled = Math.round(lit * CELLS.length);
  return (
    <svg
      viewBox="-190 -235 500 640"
      preserveAspectRatio="xMaxYMin meet"
      aria-hidden="true"
      className={`block ${className}`}
    >
      {CELLS.map(([column, row, fill], index) => {
        const isLit = index < filled;
        return (
          <polygon
            key={isLit ? `${column},${row}` : `${column},${row} unlit`}
            points={CELL}
            transform={place(column, row)}
            className={isLit ? `ring-in ${fill}` : 'fill-sc-bg-elevated'}
            style={{ '--ring-delay': `${index * 35}ms` } as CSSProperties}
          />
        );
      })}
      {mark && (
        <>
          {/* On a phone the wordmark is right beside it, and one S is enough. */}
          <polygon points={CELL} className="ring-in fill-fill-sky lg:hidden" />
          <svg
            x={-MARK_HEIGHT / 2}
            y={-MARK_HEIGHT / 2}
            width={MARK_HEIGHT}
            height={MARK_HEIGHT}
            aria-hidden="true"
            className="max-lg:hidden"
          >
            <SibylMark className="h-full w-full" />
          </svg>
        </>
      )}
    </svg>
  );
}
