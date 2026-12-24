/*
 * Draws every cell in one call. Positions, colors and visibility are buffers;
 * everything that moves is a uniform, so a frame costs the same whether the
 * map holds a hundred cells or a hundred thousand.
 */

const VERTEX = `#version 300 es
precision highp float;
layout(location=0) in vec2 a_corner;
layout(location=1) in vec2 a_from;
layout(location=2) in vec2 a_to;
layout(location=3) in vec4 a_color0;
layout(location=4) in vec4 a_color1;
layout(location=5) in vec4 a_state;
layout(location=6) in vec4 a_show;
uniform vec2 u_center;
uniform vec2 u_half;
uniform float u_zoom, u_morph, u_shade, u_lit, u_now, u_fresh, u_size, u_plate, u_intro;
uniform vec3 u_quiet, u_flash, u_plateColor;
out vec2 v_uv;
flat out vec3 v_color;
flat out float v_kind;
flat out float v_light;

float ease(float t) { return t < .5 ? 4.*t*t*t : 1. - pow(-2.*t + 2., 3.)/2.; }
float pop(float t) { float s = t - 1.; return 1. + 2.7*s*s*s + 1.7*s*s; }

void main() {
  float delay = a_color1.a;
  // Cells leave in a stream, not all at once.
  float p = ease(clamp(u_morph*1.7 - delay*.7, 0., 1.));
  vec2 way = a_to - a_from;
  vec2 center = mix(a_from, a_to, p) + vec2(-way.y, way.x)*sin(p*3.14159)*.16;

  float show = mix(a_show.x, a_show.y, p);
  float grown = 1.;
  float flash = 0.;
  if (u_fresh > 0.) {
    float age = (u_now - a_state.x)/u_fresh;
    grown = age <= 0. ? 0. : pop(min(age, 1.));
    flash = age <= 0. ? 0. : 1. - smoothstep(.6, 2.6, age);
  }
  // On arrival the map unfolds from the middle of each territory.
  float unfold = clamp((u_intro - a_show.z*.6)/.4, 0., 1.);
  grown *= u_intro >= 1. ? 1. : pop(unfold);

  float lit = mix(a_state.y, a_state.z, clamp(u_lit*1.6 - a_state.w*.6, 0., 1.));
  vec3 color = mix(a_color0.rgb, a_color1.rgb, u_shade);
  color = mix(u_quiet, color, lit);
  color = mix(color, u_flash, flash);
  v_color = mix(color, u_plateColor, u_plate);
  v_kind = floor(a_color0.a*255. + .5);
  v_light = dot(pow(v_color, vec3(2.2)), vec3(.2126, .7152, .0722));
  v_uv = a_corner;

  float size = u_size*show*grown;
  vec2 at = (center + a_corner*size - u_center)*u_zoom/u_half;
  gl_Position = vec4(at.x, -at.y, 0., 1.);
}`;

const FRAGMENT = `#version 300 es
precision highp float;
in vec2 v_uv;
flat in vec3 v_color;
flat in float v_kind;
flat in float v_light;
uniform sampler2D u_icons;
uniform float u_icon, u_iconSize, u_iconLift, u_iconDetail;
uniform vec3 u_ink, u_paper;
out vec4 outColor;
void main() {
  vec3 color = v_color;
  if (u_icon > 0.) {
    vec2 at = (v_uv + vec2(0., u_iconLift))/u_iconSize*.5 + .5;
    if (at.x > 0. && at.x < 1. && at.y > 0. && at.y < 1.) {
      vec2 tile = vec2(mod(v_kind, 8.), floor(v_kind/8.));
      float mark = textureLod(u_icons, (tile + at)/8., u_iconDetail).a;
      color = mix(color, v_light > .17 ? u_ink : u_paper, mark*u_icon);
    }
  }
  outColor = vec4(color, 1.);
}`;

/** Side of one kind's square in the icon sheet, eight to a row. */
export const ICON_TILE = 96;

export type Rgb = readonly [number, number, number];

export interface HiveFrame {
  center: { x: number; y: number };
  /** Pixels per cell radius. */
  zoom: number;
  width: number;
  height: number;
  ratio: number;
  morph: number;
  shade: number;
  lit: number;
  intro: number;
  /** Where a replay stands, as a share of all time, or null when there is none. */
  replay: { now: number; fresh: number } | null;
  colors: { page: Rgb; plate: Rgb; quiet: Rgb; ink: Rgb; paper: Rgb };
}

/** Floats and bytes per cell, in the order the shader reads them. */
export interface HiveBuffers {
  from: Float32Array;
  to: Float32Array;
  /** Color and kind. */
  color0: Uint8Array;
  /** The color being changed to, and when the cell sets off. */
  color1: Uint8Array;
  /** Birth as a share of all time, lit before, lit after, delay. */
  state: Float32Array;
  /** Shown before, shown after, place in the opening, spare. */
  show: Float32Array;
}

const BUFFERS: Array<{ name: keyof HiveBuffers; size: number; bytes: boolean }> = [
  { name: 'from', size: 2, bytes: false },
  { name: 'to', size: 2, bytes: false },
  { name: 'color0', size: 4, bytes: true },
  { name: 'color1', size: 4, bytes: true },
  { name: 'state', size: 4, bytes: false },
  { name: 'show', size: 4, bytes: false },
];

const UNIFORMS = [
  'u_center',
  'u_half',
  'u_zoom',
  'u_morph',
  'u_shade',
  'u_lit',
  'u_now',
  'u_fresh',
  'u_size',
  'u_plate',
  'u_intro',
  'u_quiet',
  'u_flash',
  'u_plateColor',
  'u_icons',
  'u_icon',
  'u_iconSize',
  'u_iconLift',
  'u_iconDetail',
  'u_ink',
  'u_paper',
] as const;

const smooth = (low: number, high: number, value: number) => {
  const t = Math.min(1, Math.max(0, (value - low) / (high - low)));
  return t * t * (3 - 2 * t);
};

function compile(gl: WebGL2RenderingContext): WebGLProgram {
  const program = gl.createProgram();
  for (const [type, source] of [
    [gl.VERTEX_SHADER, VERTEX],
    [gl.FRAGMENT_SHADER, FRAGMENT],
  ] as const) {
    const shader = gl.createShader(type);
    if (!shader) throw new Error('The graphics context is gone');
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    throw new Error(gl.getProgramInfoLog(program) ?? 'The map could not start');
  }
  return program;
}

export class HiveRenderer {
  private readonly gl: WebGL2RenderingContext;
  private readonly at: Record<(typeof UNIFORMS)[number], WebGLUniformLocation | null>;
  private readonly handles = new Map<keyof HiveBuffers, WebGLBuffer>();
  private count = 0;
  private readonly icons: WebGLTexture;

  constructor(canvas: HTMLCanvasElement) {
    const gl = canvas.getContext('webgl2', { antialias: true, alpha: false });
    if (!gl) throw new Error('This browser cannot draw the map');
    this.gl = gl;
    const program = compile(gl);
    this.at = Object.fromEntries(
      UNIFORMS.map(name => [name, gl.getUniformLocation(program, name)])
    ) as typeof this.at;

    // biome-ignore lint/correctness/useHookAtTopLevel: a WebGL call, not a React hook
    gl.useProgram(program);
    gl.bindVertexArray(gl.createVertexArray());
    this.icons = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, this.icons);
    const corners = new Float32Array(
      Array.from({ length: 6 }, (_, corner) => [
        Math.cos((corner * Math.PI) / 3),
        Math.sin((corner * Math.PI) / 3),
      ]).flat()
    );
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, corners, gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    BUFFERS.forEach(({ name, size, bytes }, index) => {
      const buffer = gl.createBuffer();
      this.handles.set(name, buffer);
      gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.enableVertexAttribArray(index + 1);
      gl.vertexAttribPointer(index + 1, size, bytes ? gl.UNSIGNED_BYTE : gl.FLOAT, bytes, 0, 0);
      gl.vertexAttribDivisor(index + 1, 1);
    });
  }

  upload(buffers: Partial<HiveBuffers>, count = this.count) {
    this.count = count;
    for (const [name, data] of Object.entries(buffers)) {
      this.gl.bindBuffer(this.gl.ARRAY_BUFFER, this.handles.get(name as keyof HiveBuffers) ?? null);
      this.gl.bufferData(this.gl.ARRAY_BUFFER, data, this.gl.DYNAMIC_DRAW);
    }
  }

  /** Eight by eight tiles, one per kind. */
  setIcons(sheet: TexImageSource) {
    const { gl } = this;
    gl.bindTexture(gl.TEXTURE_2D, this.icons);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, sheet);
    gl.generateMipmap(gl.TEXTURE_2D);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
  }

  draw(frame: HiveFrame) {
    const { gl, at } = this;
    const { zoom, colors, replay } = frame;
    gl.viewport(0, 0, frame.width * frame.ratio, frame.height * frame.ratio);
    gl.clearColor(...colors.page, 1);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.uniform2f(at.u_center, frame.center.x, frame.center.y);
    gl.uniform2f(at.u_half, frame.width / 2, frame.height / 2);
    gl.uniform1f(at.u_zoom, zoom);
    gl.uniform1f(at.u_morph, frame.morph);
    gl.uniform1f(at.u_shade, frame.shade);
    gl.uniform1f(at.u_lit, frame.lit);
    gl.uniform1f(at.u_intro, frame.intro);
    gl.uniform1f(at.u_now, replay?.now ?? 1);
    gl.uniform1f(at.u_fresh, replay?.fresh ?? 0);
    gl.uniform3f(at.u_quiet, ...colors.quiet);
    gl.uniform3f(at.u_flash, ...colors.paper);
    gl.uniform3f(at.u_plateColor, ...colors.plate);
    gl.uniform3f(at.u_ink, ...colors.ink);
    gl.uniform3f(at.u_paper, ...colors.paper);

    // A dark plate under the cells, so that gaps are seams and not holes.
    gl.uniform1f(at.u_icon, 0);
    gl.uniform1f(at.u_plate, 1);
    gl.uniform1f(at.u_size, 1.45);
    gl.drawArraysInstanced(gl.TRIANGLE_FAN, 0, 6, this.count);

    // Seams close far out, where they would only flicker.
    gl.uniform1f(at.u_plate, 0);
    gl.uniform1f(at.u_size, 1.16 - 0.26 * smooth(2.6, 7, zoom));
    const titled = smooth(78, 94, zoom);
    gl.uniform1f(at.u_icon, smooth(11, 16, zoom));
    const iconSize = 0.55 - 0.29 * titled;
    gl.uniform1f(at.u_iconSize, iconSize);
    // Told and not left to the GPU, which guesses wrong along an icon's edge.
    const pixels = iconSize * 2 * zoom * (gl.drawingBufferWidth / frame.width);
    gl.uniform1f(at.u_iconDetail, Math.max(0, Math.log2(ICON_TILE / pixels)));
    gl.uniform1f(at.u_iconLift, 0.56 * titled);
    gl.drawArraysInstanced(gl.TRIANGLE_FAN, 0, 6, this.count);
  }

  dispose() {
    this.gl.getExtension('WEBGL_lose_context')?.loseContext();
  }
}
