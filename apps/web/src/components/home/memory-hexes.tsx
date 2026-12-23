'use client';

import Link from 'next/link';
import { type CSSProperties, useMemo } from 'react';
import type { Entity } from '@/lib/api';
import { getEntityHex, getEntityShade } from '@/lib/constants/entities';
import { HEX_HOLE, HONEYCOMB_MAX, hexCorners, hexRings, honeycomb, toPoints } from '@/lib/hex';

const RADIUS = 100;
/** Past this many the rings get too thin to see. */
const MAX_RINGS = 16;
// Light falls from the upper right: how far each facet sits from its shadow
// color (0) to its own (1), starting at the top corner.
const FACETS = [1, 0.78, 0.42, 0.1, 0.36, 0.7];

export interface ProjectHex {
  id: string;
  name: string;
  /** Kinds of its memories, newest first. */
  kinds: string[];
  stuck: boolean;
}

/** Groups recent memories by project, busiest project first. */
export function projectHexes(
  projects: { id: string; name: string }[],
  memories: Entity[],
  stuckIds: Set<string>
): ProjectHex[] {
  const kinds = new Map<string, string[]>();
  for (const memory of memories) {
    const id = memory.metadata?.project_id;
    if (typeof id !== 'string') continue;
    const list = kinds.get(id);
    if (list) list.push(memory.entity_type);
    else kinds.set(id, [memory.entity_type]);
  }
  return projects
    .map(({ id, name }) => ({ id, name, kinds: kinds.get(id) ?? [], stuck: stuckIds.has(id) }))
    .sort((a, b) => Number(b.stuck) - Number(a.stuck) || b.kinds.length - a.kinds.length)
    .slice(0, HONEYCOMB_MAX);
}

/** Splits a name over at most three short lines. */
export function nameLines(name: string, width = 11): string[] {
  const lines: string[] = [];
  for (const word of name.trim().split(/\s+/)) {
    const last = lines.at(-1);
    if (last !== undefined && last.length + word.length < width) {
      lines[lines.length - 1] = `${last} ${word}`;
    } else {
      lines.push(word);
    }
  }
  const shown = lines
    .slice(0, 3)
    .map(line => (line.length > width ? `${line.slice(0, width - 1)}…` : line));
  if (lines.length > 3) shown[2] = `${shown[2].slice(0, width - 1)}…`;
  return shown;
}

function Hexagon({
  project,
  x,
  y,
  order,
}: {
  project: ProjectHex;
  x: number;
  y: number;
  order: number;
}) {
  const kinds = project.kinds.slice(0, MAX_RINGS);
  const rings = hexRings(RADIUS - 4, kinds.length);
  const lines = nameLines(project.name);
  const longest = Math.max(...lines.map(line => line.length));
  const size = Math.min(19, (HEX_HOLE * RADIUS * 2.6) / longest);

  return (
    <Link href={`/projects/${project.id}`} className="group/hex">
      <g transform={`translate(${x.toFixed(2)} ${y.toFixed(2)})`}>
        <title>
          {project.name}: {project.kinds.length} recent{' '}
          {project.kinds.length === 1 ? 'memory' : 'memories'}
          {project.stuck ? ', something is stuck' : ''}
        </title>
        <polygon points={toPoints(hexCorners(RADIUS - 4))} className="fill-fill-ink" />
        {rings.map((facets, ring) => {
          const lit = getEntityHex(kinds[ring]);
          const shade = getEntityShade(kinds[ring]);
          return (
            // Rings are drawn from the rim inward, so position is their identity.
            <g
              key={ring}
              className="ring-in"
              style={{ '--ring-delay': `${order * 90 + ring * 45}ms` } as CSSProperties}
            >
              {facets.map((points, side) => {
                const fill = `color-mix(in srgb, ${lit} ${FACETS[side] * 100}%, ${shade})`;
                return (
                  <polygon
                    key={points}
                    points={points}
                    style={{ fill, stroke: fill }}
                    strokeWidth={0.5}
                    strokeLinejoin="round"
                  />
                );
              })}
            </g>
          );
        })}
        <polygon
          points={toPoints(hexCorners(RADIUS - 5))}
          fill="none"
          strokeWidth={6}
          className={
            project.stuck
              ? 'stroke-sc-fg-primary'
              : 'stroke-transparent group-hover/hex:stroke-fill-magenta group-focus-visible/hex:stroke-fill-magenta'
          }
        />
        <text
          textAnchor="middle"
          className="fill-fill-paper font-bold font-wide"
          style={{ fontSize: size }}
        >
          {lines.map((line, index) => (
            <tspan
              key={line}
              x={0}
              y={(index - (lines.length - 1) / 2) * size * 1.05 + size * 0.34}
            >
              {line}
            </tspan>
          ))}
        </text>
      </g>
    </Link>
  );
}

/** The team's projects as a honeycomb, one ring for each recent memory. */
export function MemoryHexes({ projects }: { projects: ProjectHex[] }) {
  const cells = useMemo(() => honeycomb(projects.length), [projects.length]);
  if (cells.length === 0) return null;

  const halfWidth = (Math.max(...cells.map(cell => cell.x)) + Math.sqrt(3) / 2) * RADIUS + 4;
  const halfHeight = (Math.max(...cells.map(cell => cell.y)) + 1) * RADIUS + 4;
  const stuck = projects.filter(project => project.stuck);

  return (
    <figure>
      <svg
        viewBox={`${-halfWidth} ${-halfHeight} ${halfWidth * 2} ${halfHeight * 2}`}
        role="group"
        aria-label="Projects, drawn as hexagons with a ring for each recent memory"
        className="mx-auto block max-h-[30rem] w-full"
      >
        {projects.map((project, index) => (
          <Hexagon
            key={project.id}
            project={project}
            x={cells[index].x * RADIUS}
            y={cells[index].y * RADIUS}
            order={index}
          />
        ))}
      </svg>
      <figcaption className="mt-3 text-center text-sc-fg-muted">
        one ring for every memory.
        {stuck.length === 1 && ` ${stuck[0].name} is the one that's stuck.`}
      </figcaption>
    </figure>
  );
}
