import Link from 'next/link';
import type { Entity } from '@/lib/api';
import { getEntityHex, getEntityShade } from '@/lib/constants/entities';
import { withProjectsContext } from '@/lib/constants/navigation';
import { hexCorners, hexRings, toPoints } from '@/lib/hex';

const RADIUS = 100;
/** Past this many the rings get too thin to see. */
const MAX_RINGS = 16;
// How far each side sits from its shadow color (0) to its own (1), top corner first.
const FACETS = [1, 0.78, 0.42, 0.1, 0.36, 0.7];

/** A project's memories as one hexagon: a ring for each recent one, how many in the middle. */
export function ProjectHex({
  projectId,
  memories,
  more,
}: {
  projectId: string;
  /** Newest first. */
  memories: Entity[];
  /** There are older ones past these, so the number would be a guess. */
  more: boolean;
}) {
  if (memories.length === 0) return null;
  const kinds = memories.slice(0, MAX_RINGS).map(memory => memory.entity_type);
  const count = more ? null : memories.length;
  const noun = count === 1 ? 'memory' : 'memories';

  return (
    <Link
      href={withProjectsContext('/memory', projectId)}
      aria-label={`${count ?? ''} ${noun} in this project`.trim()}
      className="group/hex block w-52 shrink-0 max-sm:w-32"
    >
      <svg viewBox="-87 -100 174 200" aria-hidden="true" className="block w-full">
        <polygon points={toPoints(hexCorners(RADIUS))} className="fill-fill-ink" />
        {hexRings(RADIUS - 7, kinds.length).map((facets, ring) => (
          // Rings are drawn from the rim inward, so position is their identity.
          <g key={ring}>
            {facets.map((points, side) => {
              const color = `color-mix(in srgb, ${getEntityHex(kinds[ring])} ${FACETS[side] * 100}%, ${getEntityShade(kinds[ring])})`;
              return (
                <polygon
                  key={points}
                  points={points}
                  style={{ fill: color, stroke: color }}
                  strokeWidth={0.5}
                />
              );
            })}
          </g>
        ))}
        {count !== null && (
          <text
            textAnchor="middle"
            y={6}
            className="fill-fill-paper text-[2.6rem] font-extrabold font-widest"
          >
            {count}
          </text>
        )}
        <text
          textAnchor="middle"
          y={count === null ? 5 : 25}
          className="fill-fill-paper text-[0.95rem] font-semibold group-hover/hex:underline"
        >
          {noun}
        </text>
      </svg>
    </Link>
  );
}
