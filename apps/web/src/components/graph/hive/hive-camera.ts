/** Where the map is looked at from. Zoom is in pixels per cell radius. */
export interface Camera {
  x: number;
  y: number;
  zoom: number;
}

export interface Box {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
}

/** How far in from each edge the map keeps clear, in pixels. */
export interface Margin {
  top: number;
  right: number;
  bottom: number;
  left: number;
}

/** The camera that shows a whole box inside the given margins. */
export function viewOf(
  box: Box,
  width: number,
  height: number,
  margin: Margin,
  most = Number.POSITIVE_INFINITY
): Camera {
  const roomX = Math.max(80, width - margin.left - margin.right);
  const roomY = Math.max(80, height - margin.top - margin.bottom);
  const zoom = Math.min(most, roomX / (box.maxX - box.minX + 3), roomY / (box.maxY - box.minY + 3));
  return {
    x: (box.minX + box.maxX) / 2 - (margin.left - margin.right) / 2 / zoom,
    y: (box.minY + box.maxY) / 2 - (margin.top - margin.bottom) / 2 / zoom,
    zoom,
  };
}

const CURVE = 1.3;

/**
 * A flight between two views that pulls out as it travels and closes in on
 * arrival (van Wijk and Nuij, "Smooth and efficient zooming and panning").
 */
export function flight(from: Camera, to: Camera, width: number) {
  const w0 = width / from.zoom;
  const w1 = width / to.zoom;
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  const d2 = dx * dx + dy * dy;
  const d = Math.sqrt(d2);
  if (d < 1e-4) {
    const length = Math.abs(Math.log(w1 / w0)) / CURVE;
    return {
      length,
      at: (t: number): Camera => ({
        x: from.x + dx * t,
        y: from.y + dy * t,
        zoom: width / (w0 * (w1 / w0) ** t),
      }),
    };
  }
  const c2 = CURVE * CURVE;
  const c4 = c2 * c2;
  const b0 = (w1 * w1 - w0 * w0 + c4 * d2) / (2 * w0 * c2 * d);
  const b1 = (w1 * w1 - w0 * w0 - c4 * d2) / (2 * w1 * c2 * d);
  const r0 = Math.log(Math.sqrt(b0 * b0 + 1) - b0);
  const r1 = Math.log(Math.sqrt(b1 * b1 + 1) - b1);
  const length = (r1 - r0) / CURVE;
  return {
    length,
    at: (t: number): Camera => {
      const s = t * length;
      const u = (w0 / (c2 * d)) * (Math.cosh(r0) * Math.tanh(CURVE * s + r0) - Math.sinh(r0));
      return {
        x: from.x + u * dx,
        y: from.y + u * dy,
        zoom: width / ((w0 * Math.cosh(r0)) / Math.cosh(CURVE * s + r0)),
      };
    },
  };
}
