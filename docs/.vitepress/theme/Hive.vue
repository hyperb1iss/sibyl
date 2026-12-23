<script setup lang="ts">
// Six agents that are nothing alike, one Sibyl in the middle.
const RADIUS = 100;
const STEP = Math.sqrt(3) * RADIUS + 7;

const corners = Array.from({ length: 6 }, (_, i) => {
  const angle = (Math.PI / 180) * (60 * i - 90);
  return `${(RADIUS * Math.cos(angle)).toFixed(2)},${(RADIUS * Math.sin(angle)).toFixed(2)}`;
}).join(" ");

const agents = [
  { name: ["Claude", "Code"], fill: "#ffb86c" },
  { name: ["Codex"], fill: "#9d78ff" },
  { name: ["Cursor"], fill: "#f1fa8c" },
  { name: ["your team's", "agents"], fill: "#ff6ac1" },
  { name: ["the ones", "you build"], fill: "#50fa7b" },
  { name: ["OpenCode"], fill: "#3aa9f5" },
].map((agent, i) => {
  const angle = (Math.PI / 180) * (60 * i - 120);
  return { ...agent, x: STEP * Math.cos(angle), y: STEP * Math.sin(angle) };
});
</script>

<template>
  <svg
    class="hive"
    viewBox="-282 -262 564 524"
    role="img"
    aria-label="Claude Code, Codex, Cursor, OpenCode, the agents you build and your team's agents, all around one Sibyl"
  >
    <g v-for="agent in agents" :key="agent.fill" :transform="`translate(${agent.x} ${agent.y})`">
      <polygon :points="corners" :fill="agent.fill" />
      <text
        v-for="(line, n) in agent.name"
        :key="line"
        text-anchor="middle"
        :y="8 + (n - (agent.name.length - 1) / 2) * 27"
      >
        {{ line }}
      </text>
    </g>
    <g transform="scale(0.95) translate(-91.2 -103)">
      <path
        fill="#e135ff"
        d="M98.56 1.96A14.74 14.74 0 0 0 83.82 1.96L19.16 39.29L18.41 40.59L60.34 64.82L61.09 63.52L91.19 46.15L160.27 86.02A14.74 14.74 0 0 0 182.38 73.25L182.38 58.86A14.74 14.74 0 0 0 175.01 46.1Z"
      />
      <path
        class="floor"
        d="M83.82 204.04A14.74 14.74 0 0 0 98.56 204.04L163.22 166.71L163.97 165.41L122.04 141.18L121.29 142.48L91.19 159.85L22.11 119.98A14.74 14.74 0 0 0 0 132.75L0 147.14A14.74 14.74 0 0 0 7.37 159.9Z"
      />
      <path
        class="ink"
        d="M19.16 39.29L7.37 46.1A14.74 14.74 0 0 0 0 58.86L0 63.95A14.74 14.74 0 0 0 7.37 76.72L163.22 166.71L175.01 159.9A14.74 14.74 0 0 0 182.38 147.14L182.38 142.05A14.74 14.74 0 0 0 175.01 129.28Z"
      />
    </g>
  </svg>
</template>

<style scoped>
.hive {
  display: block;
  width: 100%;
  max-width: 38rem;
  margin: 0 auto;
}

text {
  fill: #07050d;
  font-size: 25px;
  font-weight: 700;
  font-stretch: 108%;
}

.floor {
  fill: var(--hex-floor);
}

.ink {
  fill: var(--vp-c-text-1);
}
</style>
