/** Limits and physics for the graph page. */
export const GRAPH_DEFAULTS = {
  MAX_EDGES: 2500,
  /**
   * A reservoir the canvas draws from per area, not a set it renders all at
   * once: only opened areas put their members on screen, so this buys depth
   * per area instead of clutter.
   */
  SEMANTIC_MAX_NODES: 1500,
  WARMUP_TICKS: 100,
  COOLDOWN_TICKS: 200,
  ALPHA_DECAY: 0.015, // Slower decay = more stable layout
  VELOCITY_DECAY: 0.25, // Lower = more momentum
  FIT_PADDING: 60,
} as const;
