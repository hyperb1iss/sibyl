import { getEntityHex } from '@/lib/constants/entities';

/** A kind's hexagon, edged in ink the way the map draws it so it holds on a light page. */
export function KindHex({ type, solid = false }: { type: string; solid?: boolean }) {
  return (
    <span aria-hidden="true" className="hex grid w-5 shrink-0 place-items-center bg-fill-ink">
      <span
        className="hex w-4.25"
        style={{ backgroundColor: solid ? 'currentColor' : getEntityHex(type) }}
      />
    </span>
  );
}
