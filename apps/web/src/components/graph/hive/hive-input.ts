import type { Point } from './hive-overlay';

interface HiveGestures {
  hover: (at: Point) => void;
  leave: () => void;
  press: (at: Point) => void;
  /** A finger or a button went down: whatever was moving stops. */
  grab: () => void;
  drag: (by: Point) => void;
  /** Let go while still moving. */
  fling: (speed: Point) => void;
  zoom: (factor: number, at: Point) => void;
}

/** A press that moves farther than this is a drag. */
const SLOP = 5;

/** Turns pointers and the wheel into gestures. Returns what undoes it. */
export function listen(surface: HTMLElement, gestures: HiveGestures): () => void {
  const stop = new AbortController();
  const { signal } = stop;
  const pointers = new Map<number, Point>();
  let moved = 0;
  let last = { speed: { x: 0, y: 0 }, time: 0 };
  const local = (event: MouseEvent): Point => {
    const box = surface.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  };

  surface.addEventListener(
    'pointerdown',
    event => {
      // Other buttons, and control on a Mac, open the browser's own menu.
      if (event.button !== 0 || event.ctrlKey) return;
      surface.setPointerCapture(event.pointerId);
      pointers.set(event.pointerId, local(event));
      if (pointers.size === 1) moved = 0;
      last = { speed: { x: 0, y: 0 }, time: event.timeStamp };
      gestures.grab();
    },
    { signal }
  );
  surface.addEventListener(
    'pointermove',
    event => {
      const at = local(event);
      // A release can go missing, for one when the browser opens a menu.
      if (event.buttons === 0) pointers.delete(event.pointerId);
      const before = pointers.get(event.pointerId);
      if (!before) {
        gestures.hover(at);
        return;
      }
      pointers.set(event.pointerId, at);
      moved += Math.hypot(at.x - before.x, at.y - before.y);
      const other = [...pointers].find(([id]) => id !== event.pointerId)?.[1];
      if (other) {
        const wide = Math.hypot(at.x - other.x, at.y - other.y);
        const was = Math.hypot(before.x - other.x, before.y - other.y);
        const middle = { x: (at.x + other.x) / 2, y: (at.y + other.y) / 2 };
        gestures.zoom(wide / Math.max(1, was), middle);
        return;
      }
      if (moved < SLOP) return;
      const by = { x: at.x - before.x, y: at.y - before.y };
      last = { speed: by, time: event.timeStamp };
      gestures.drag(by);
    },
    { signal }
  );
  surface.addEventListener(
    'pointerup',
    event => {
      if (!pointers.delete(event.pointerId) || pointers.size > 0) return;
      if (moved < SLOP) gestures.press(local(event));
      else if (event.timeStamp - last.time < 60) gestures.fling(last.speed);
    },
    { signal }
  );
  surface.addEventListener('pointercancel', event => pointers.delete(event.pointerId), { signal });
  surface.addEventListener('pointerleave', gestures.leave, { signal });
  surface.addEventListener(
    'wheel',
    event => {
      event.preventDefault();
      // A pinch on a trackpad arrives as small steps with control held.
      const strength = event.ctrlKey ? 0.012 : 0.0022;
      gestures.zoom(Math.exp(-event.deltaY * strength), local(event));
    },
    { signal, passive: false }
  );
  return () => stop.abort();
}
