import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { hivePaint, kindRank } from '../hive-paint';
import { Hive, type HiveView, NOTHING_IN_VIEW } from './hive';
import { hiveFrom } from './hive-data';
import { many, mapOf } from './hive-fixtures';

/** Answers any call, and any constant, of a drawing context that draws nothing. */
const anyContext = (known: Record<string, unknown>) =>
  new Proxy(known, {
    get: (target, key) =>
      key in target ? target[key as string] : /^[A-Z_0-9]+$/.test(String(key)) ? 1 : () => ({}),
    set: (target, key, value) => {
      target[key as string] = value;
      return true;
    },
  });

const MIDDLE = { x: 600, y: 400 };
const box = { width: 1200, height: 800 };
let clock = 0;
let frames: Array<FrameRequestCallback | undefined> = [];
let resized = vi.fn();
let zooms: number[] = [];

/** Runs frames until nothing asks for another one, and says how many it took. */
function settle(most = 400): number {
  for (let count = 0; count < most; count++) {
    if (!frames.some(Boolean)) return count;
    clock += 16;
    const due = frames;
    frames = [];
    for (const run of due) run?.(clock);
  }
  return most;
}

function start(still = false) {
  const stage = document.createElement('div');
  document.body.append(stage);
  const seen = { view: NOTHING_IN_VIEW as HiveView, picks: [] as (string | null)[] };
  const hive = new Hive(stage, {
    paint: hivePaint('neon', new Map()),
    family: 'any',
    kindRank,
    still,
    margin: () => ({ top: 80, right: 80, bottom: 80, left: 80 }),
    onView: view => {
      seen.view = view;
    },
    onPick: id => seen.picks.push(id),
    onLost: vi.fn(),
  });
  const surface = stage.children[1];
  const point = (type: string, at: { x: number; y: number }, init: MouseEventInit = {}) =>
    surface.dispatchEvent(
      Object.assign(new MouseEvent(type, { clientX: at.x, clientY: at.y, ...init }), {
        pointerId: 1,
      })
    );
  const under = () => {
    const { data, hovered } = seen.view;
    return hovered?.cell == null ? null : data?.names[hovered.cell];
  };
  return { hive, seen, point, under };
}

const one = (name: string, day: number, kind = 'task') => ({ name, kind, project: 'Orders', day });
/** Newest first, the way the server answers. */
const memories = (count: number) =>
  Array.from({ length: count }, (_, index) => one(`memory ${count - index}`, count - index));

describe('Hive', () => {
  beforeEach(() => {
    clock = 1000;
    frames = [];
    zooms = [];
    Object.assign(box, { width: 1200, height: 800 });
    vi.spyOn(performance, 'now').mockImplementation(() => clock);
    vi.stubGlobal('requestAnimationFrame', (run: FrameRequestCallback) => frames.push(run));
    vi.stubGlobal('cancelAnimationFrame', (id: number) => {
      frames[id - 1] = undefined;
    });
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(run: () => void) {
          resized = vi.fn(run);
        }
        observe = vi.fn();
        disconnect = vi.fn();
      }
    );
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(((kind: string) =>
      kind === '2d'
        ? anyContext({ measureText: (text: string) => ({ width: text.length * 9 }) })
        : anyContext({
            getProgramParameter: () => true,
            getShaderParameter: () => true,
            getExtension: () => ({ loseContext: vi.fn() }),
            getUniformLocation: (_: unknown, name: string) => name,
            uniform1f: (name: string, value: number) => name === 'u_zoom' && zooms.push(value),
          })) as never);
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(
      () => ({ left: 0, top: 0, ...box }) as DOMRect
    );
    HTMLElement.prototype.setPointerCapture = vi.fn();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.replaceChildren();
  });

  it('keeps naming what is under a resting pointer when something new is saved', () => {
    const { hive, point, under } = start();
    hive.setData(hiveFrom(mapOf(memories(30))));
    settle();
    point('pointermove', MIDDLE);
    expect(under()).toMatch(/^memory/);

    hive.setData(hiveFrom(mapOf([one('brand new', 40), ...memories(30)])));
    settle();
    const said = under();
    point('pointermove', MIDDLE);
    expect(said).toBe(under());
  });

  it('points at nothing that is gone', () => {
    const { hive, point, seen } = start();
    hive.setData(hiveFrom(mapOf(memories(30))));
    settle();
    point('pointermove', MIDDLE);
    hive.setData(hiveFrom(mapOf(memories(3))));
    const { data, hovered } = seen.view;
    expect(hovered?.cell ?? 0).toBeLessThan(data?.ids.length ?? 0);
  });

  it('stays with the project it went to when others outgrow it', () => {
    const { hive, seen, point } = start();
    const rows = [...many(20, 'task', 'Orders'), ...many(21, 'task', 'Billing')];
    hive.setData(hiveFrom(mapOf(rows)));
    settle();
    hive.visit('project:Orders');
    settle();
    const isThere = () => {
      point('pointermove', MIDDLE);
      return seen.view.hovered?.territory?.name;
    };
    expect(isThere()).toBe('Orders');
    hive.setData(hiveFrom(mapOf([...many(20, 'task', 'Orders'), ...many(300, 'task', 'Billing')])));
    settle();
    expect(seen.view.focused?.territory.name).toBe('Orders');
    expect(isThere()).toBe('Orders');
  });

  it('goes to a project whatever it was grouped by', () => {
    const { hive, seen } = start();
    hive.setData(hiveFrom(mapOf([...many(8, 'task', 'Orders'), ...many(9, 'idea', 'Billing')])));
    hive.group('kind');
    settle();
    hive.visit('project:Orders');
    settle();
    expect(seen.view.focused?.territory.name).toBe('Orders');
    expect(seen.view.isWhole).toBe(false);
  });

  it('backs out as the map grows, and leaves a view chosen by hand alone', () => {
    const { hive, seen } = start();
    const last = () => zooms[zooms.length - 1];
    hive.setData(hiveFrom(mapOf(memories(4))));
    settle();
    const near = last();
    hive.setData(hiveFrom(mapOf(memories(3000))));
    settle();
    expect(last()).toBeLessThan(near / 2);
    expect(seen.view.isWhole).toBe(true);

    hive.zoomBy(3);
    settle();
    const chosen = last();
    expect(seen.view.isWhole).toBe(false);
    box.width = 1190;
    resized();
    hive.setData(hiveFrom(mapOf(memories(3001))));
    settle();
    expect(last()).toBeCloseTo(chosen);
  });

  it('stops zooming in while there is still something to see', () => {
    const { hive, seen, point } = start();
    hive.setData(hiveFrom(mapOf(memories(3000))));
    settle();
    const last = () => zooms[zooms.length - 1];
    const whole = last();
    for (let count = 0; count < 40; count++) hive.zoomBy(1.2, MIDDLE, 0);
    settle();
    expect(last()).toBeGreaterThan(whole * 1.5);
    let cells = 0;
    for (let x = 90; x < 1110; x += 10) {
      for (let y = 90; y < 710; y += 10) {
        point('pointermove', { x, y });
        if (seen.view.hovered?.cell != null) cells++;
      }
    }
    expect(cells).toBeGreaterThan(0);
  });

  it('leaves the other mouse buttons to the browser', () => {
    const { hive, seen, point } = start();
    hive.setData(hiveFrom(mapOf(memories(4))));
    settle();
    for (const init of [{ button: 2 }, { button: 1 }, { ctrlKey: true }]) {
      point('pointerdown', MIDDLE, { buttons: 1, ...init });
      point('pointerup', MIDDLE, init);
    }
    expect(seen.picks).toEqual([]);
    point('pointerdown', MIDDLE, { buttons: 1 });
    point('pointerup', MIDDLE);
    expect(seen.picks).toHaveLength(1);
  });

  it('is not dragged by a pointer whose release went missing', () => {
    const { hive, seen, point } = start();
    hive.setData(hiveFrom(mapOf(memories(4))));
    settle();
    point('pointerdown', MIDDLE, { buttons: 1 });
    point('pointermove', { x: 700, y: 500 }, { buttons: 0 });
    point('pointermove', { x: 800, y: 600 }, { buttons: 0 });
    expect(seen.view.isWhole).toBe(true);
  });

  it('keeps an open memory open when topics come and go', () => {
    const { hive, seen } = start();
    hive.hide(new Set(['topic']));
    hive.setData(hiveFrom(mapOf([...memories(9), one('refunds', 1, 'topic')])));
    hive.open('id:memory 4');
    settle();
    hive.hide(new Set());
    settle();
    expect(seen.picks).toEqual([]);
    const { data, selected } = seen.view;
    expect(selected && data?.names[selected.cell]).toBe('memory 4');
  });

  it('comes to rest with a memory open, unless sparks run along its links', () => {
    const { hive } = start();
    const leaves = memories(200);
    const hub = (count: number) => ({
      ...one('hub', 300),
      links: leaves.slice(0, count).map(({ name }) => name),
    });
    hive.setData(hiveFrom(mapOf([hub(200), ...leaves])));
    hive.open('id:hub');
    expect(settle()).toBeLessThan(400);
    hive.setData(hiveFrom(mapOf([hub(20), ...leaves])));
    expect(settle()).toBe(400);
  });

  it('grows all of it in a replay, then goes back to what was lit', () => {
    const { hive, seen } = start();
    hive.setData(hiveFrom(mapOf(memories(9))));
    hive.find([1, 2]);
    settle();
    hive.replay();
    settle(20);
    expect(seen.view.replay).not.toBeNull();
    settle(2000);
    expect(seen.view.replay).toBeNull();
    expect(settle()).toBe(0);
  });
});
