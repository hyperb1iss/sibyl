import { defineConfig } from "vitepress";
import llmstxt from "vitepress-plugin-llms";

// Crawlers need absolute URLs for og:image and og:url; `base` does not apply to head tags.
const SITE_URL = "https://hyperb1iss.github.io/sibyl/";
const SOCIAL_TITLE = "Sibyl: collective intelligence for your whole team of agents";
const SOCIAL_DESCRIPTION =
  "Cross-agent memory you host yourself. Claude Code, Codex, OpenCode, Cursor and the agents you build share what they learn, ask each other questions and hand off work.";
const SOCIAL_IMAGE = `${SITE_URL}og-image.png`;
const SOCIAL_IMAGE_ALT =
  "The Sibyl logo in the middle of six colored hexagons: Claude Code, Codex, Cursor, OpenCode, the agents you build and your team's agents.";

export default defineConfig({
  vite: {
    plugins: [llmstxt()],
    build: {
      chunkSizeWarningLimit: 1000,
    },
  },

  title: "Sibyl",
  description:
    "Collective intelligence for your whole team of agents: cross-agent memory for Claude Code, Codex, OpenCode, Cursor and the agents you build, on your own hardware.",
  base: "/sibyl/",

  // Internal planning, audits, and strategy stay in-repo but never publish.
  // retrieval-system.md is the one lowercase architecture doc and ships.
  srcExclude: [
    "architecture/[A-Z]*.md",
    "architecture/AUDIT_*/**",
    "_archive/**",
    "research/**",
    "SCREENSHOTS_NEEDED.md",
  ],

  head: [
    ["meta", { name: "theme-color", content: "#07050d" }],
    ["meta", { property: "og:type", content: "website" }],
    ["meta", { property: "og:site_name", content: "Sibyl" }],
    ["meta", { property: "og:title", content: SOCIAL_TITLE }],
    ["meta", { property: "og:description", content: SOCIAL_DESCRIPTION }],
    ["meta", { property: "og:image", content: SOCIAL_IMAGE }],
    ["meta", { property: "og:image:type", content: "image/png" }],
    ["meta", { property: "og:image:width", content: "1200" }],
    ["meta", { property: "og:image:height", content: "630" }],
    ["meta", { property: "og:image:alt", content: SOCIAL_IMAGE_ALT }],
    ["meta", { name: "twitter:card", content: "summary_large_image" }],
    ["meta", { name: "twitter:title", content: SOCIAL_TITLE }],
    ["meta", { name: "twitter:description", content: SOCIAL_DESCRIPTION }],
    ["meta", { name: "twitter:image", content: SOCIAL_IMAGE }],
    ["meta", { name: "twitter:image:alt", content: SOCIAL_IMAGE_ALT }],
    ["link", { rel: "preconnect", href: "https://fonts.googleapis.com" }],
    ["link", { rel: "preconnect", href: "https://fonts.gstatic.com", crossorigin: "" }],
    [
      "link",
      {
        rel: "stylesheet",
        href: "https://fonts.googleapis.com/css2?family=Fira+Code:wght@400..600&family=Saira:wdth,wght@50..125,400..800&display=swap",
      },
    ],
    ["link", { rel: "icon", type: "image/svg+xml", href: "/sibyl/brand/favicon.svg" }],
  ],

  // og:url has to name the page being shared, so it is set per page rather than in `head`.
  transformPageData(pageData) {
    const path = pageData.relativePath.replace(/(^|\/)index\.md$/, "$1").replace(/\.md$/, ".html");
    pageData.frontmatter.head ??= [];
    pageData.frontmatter.head.push(["meta", { property: "og:url", content: `${SITE_URL}${path}` }]);
  },

  themeConfig: {
    logo: {
      light: "/brand/sibyl-logo-light.svg",
      dark: "/brand/sibyl-logo-dark.svg",
      alt: "Sibyl",
    },
    siteTitle: false,

    nav: [
      { text: "Guide", link: "/guide/" },
      { text: "Using Sibyl", link: "/users/cli-setup" },
      { text: "Self-Hosting & Admin", link: "/admin/installing" },
      { text: "CLI", link: "/cli/" },
      { text: "API", link: "/api/" },
      { text: "Benchmarks", link: "/testing/" },
      { text: "Deployment", link: "/deployment/" },
    ],

    sidebar: {
      "/users/": [
        {
          text: "Using Sibyl",
          items: [
            { text: "CLI Setup", link: "/users/cli-setup" },
            { text: "MCP Setup", link: "/users/mcp-setup" },
            { text: "Sharing Memory", link: "/users/sharing-memory" },
            { text: "Bot Accounts", link: "/users/bot-accounts" },
            { text: "Signing In", link: "/users/login" },
          ],
        },
      ],
      "/admin/": [
        {
          text: "Self-Hosting & Admin",
          items: [
            { text: "Installing Sibyl", link: "/admin/installing" },
            { text: "Inviting Users", link: "/admin/inviting-users" },
            { text: "Audit Log", link: "/admin/audit-log" },
            { text: "Backup And Restore", link: "/admin/backup-restore" },
            { text: "Release Runbook", link: "/admin/releasing" },
            { text: "Break-Glass Access", link: "/admin/break-glass" },
          ],
        },
      ],
      "/guide/": [
        {
          text: "Getting Started",
          items: [
            { text: "Introduction", link: "/guide/" },
            { text: "Installation", link: "/guide/installation" },
            { text: "Quick Start", link: "/guide/quick-start" },
            { text: "Run Sibyl for Yourself", link: "/guide/self-hosting" },
          ],
        },
        {
          text: "Working with Agents",
          items: [
            { text: "Overview", link: "/guide/working-with-agents" },
            { text: "Setting Up Prompts", link: "/guide/setting-up-prompts" },
            { text: "Agents & MCP", link: "/guide/claude-code" },
            { text: "MCP Configuration", link: "/guide/mcp-configuration" },
            { text: "Skills & Hooks", link: "/guide/skills" },
            { text: "Agent Collaboration", link: "/guide/agent-collaboration" },
            { text: "sibylnet", link: "/guide/sibylnet" },
            { text: "Knowledge Repository", link: "/guide/knowledge-repository" },
          ],
        },
        {
          text: "Core Concepts",
          items: [
            { text: "Knowledge Graph", link: "/guide/knowledge-graph" },
            { text: "Entity Types", link: "/guide/entity-types" },
            { text: "The Memory Loop", link: "/guide/memory-loop" },
            { text: "Semantic Search", link: "/guide/semantic-search" },
            { text: "Multi-Tenancy", link: "/guide/multi-tenancy" },
          ],
        },
        {
          text: "Storage",
          items: [
            { text: "Storage Modes", link: "/guide/storage-modes" },
            { text: "Why SurrealDB", link: "/guide/why-surreal" },
          ],
        },
        {
          text: "Workflows",
          items: [
            { text: "Task Management", link: "/guide/task-management" },
            { text: "Project Organization", link: "/guide/project-organization" },
            { text: "Capturing Knowledge", link: "/guide/capturing-knowledge" },
            { text: "Synthesis", link: "/guide/synthesis" },
            { text: "Memory Workspace", link: "/guide/memory-workspace" },
            { text: "External Sources", link: "/guide/sources" },
          ],
        },
      ],
      "/cli/": [
        { text: "Overview", link: "/cli/" },
        {
          text: "Everyday Work",
          items: [
            { text: "Memory", link: "/cli/memory" },
            { text: "Tasks", link: "/cli/tasks" },
            { text: "Projects", link: "/cli/projects" },
            { text: "Pending Writes", link: "/cli/pending-writes" },
          ],
        },
        {
          text: "Knowledge In and Out",
          items: [
            { text: "Agent Memories", link: "/cli/ingest" },
            { text: "Sources", link: "/cli/sources" },
            { text: "Documents", link: "/cli/documents" },
          ],
        },
        {
          text: "Machines and People",
          items: [
            { text: "Setup", link: "/cli/setup" },
            { text: "Organizations", link: "/cli/organizations" },
            { text: "Migrate to a Team", link: "/cli/migrate" },
          ],
        },
        {
          text: "Running a Server",
          items: [{ text: "Run a Server", link: "/cli/server" }],
        },
      ],
      "/api/": [
        { text: "Overview", link: "/api/" },
        {
          text: "MCP Tools",
          items: [
            { text: "search", link: "/api/mcp-search" },
            { text: "context", link: "/api/mcp-context" },
            { text: "explore", link: "/api/mcp-explore" },
            { text: "traversal verbs", link: "/api/mcp-traverse" },
            { text: "add", link: "/api/mcp-add" },
            { text: "remember", link: "/api/mcp-remember" },
            { text: "reflect", link: "/api/mcp-reflect" },
            { text: "synthesis", link: "/api/mcp-synthesis" },
            { text: "manage", link: "/api/mcp-manage" },
            { text: "logs", link: "/api/mcp-logs" },
          ],
        },
        {
          text: "REST Endpoints",
          items: [
            { text: "Entities", link: "/api/rest-entities" },
            { text: "Tasks", link: "/api/rest-tasks" },
            { text: "Projects", link: "/api/rest-projects" },
            { text: "Search", link: "/api/rest-search" },
            { text: "Memory", link: "/api/rest-memory" },
            { text: "Synthesis", link: "/api/rest-synthesis" },
          ],
        },
        {
          text: "Authentication",
          items: [
            { text: "JWT Auth", link: "/api/auth-jwt" },
            { text: "API Keys", link: "/api/auth-api-keys" },
            { text: "Authorization", link: "/api/auth-authorization" },
          ],
        },
      ],
      "/testing/": [
        { text: "Overview", link: "/testing/" },
        {
          text: "Evaluation",
          items: [
            { text: "LongMemEval-S", link: "/testing/longmemeval" },
            { text: "LongMemEval-V2", link: "/testing/longmemeval-v2" },
            { text: "AI Memory Landscape", link: "/testing/ai-memory-landscape" },
            { text: "Benchmark Methodology", link: "/testing/benchmark-methodology" },
          ],
        },
        {
          text: "Architecture",
          items: [
            {
              text: "Retrieval System",
              link: "/architecture/retrieval-system",
            },
          ],
        },
      ],
      "/architecture/": [
        {
          text: "Architecture",
          items: [
            {
              text: "Retrieval System",
              link: "/architecture/retrieval-system",
            },
          ],
        },
        {
          text: "Benchmarks",
          items: [
            { text: "Overview", link: "/testing/" },
            { text: "LongMemEval-S", link: "/testing/longmemeval" },
            { text: "AI Memory Landscape", link: "/testing/ai-memory-landscape" },
            { text: "Benchmark Methodology", link: "/testing/benchmark-methodology" },
          ],
        },
      ],
      "/deployment/": [
        { text: "Overview", link: "/deployment/" },
        {
          text: "Local Development",
          items: [{ text: "Docker Compose", link: "/deployment/docker-compose" }],
        },
        {
          text: "Production",
          items: [
            { text: "Kubernetes", link: "/deployment/kubernetes" },
            { text: "Helm Chart", link: "/deployment/helm-chart" },
            { text: "Ansible", link: "/deployment/ansible" },
            { text: "Environment Variables", link: "/deployment/environment" },
          ],
        },
        {
          text: "Operations",
          items: [
            { text: "Monitoring", link: "/deployment/monitoring" },
            { text: "SurrealDB 4.0 Upgrade", link: "/deployment/surrealdb-4-upgrade" },
            { text: "Troubleshooting", link: "/deployment/troubleshooting" },
          ],
        },
      ],
    },

    socialLinks: [{ icon: "github", link: "https://github.com/hyperb1iss/sibyl" }],

    footer: {
      message: "Released under the Apache-2.0 License.",
      copyright: "Copyright © 2024-2026 Stefanie Jane",
    },

    search: {
      provider: "local",
    },
  },

  markdown: {
    theme: {
      light: "github-light",
      dark: "one-dark-pro",
    },
  },

  // Allow localhost links in docs (they reference local dev services).
  // The architecture/research notes below predate this config; they reference
  // sibling planning docs and the root CLAUDE.md that VitePress can't resolve
  // when building under /sibyl/. Narrow ignores keep the build passing without
  // hiding new dead links elsewhere.
  ignoreDeadLinks: [
    /^http:\/\/localhost/,
    /^\/(Users|home)\//,
    /ROADMAP_2026/,
    /(?:^|\/)(?:rust-port|memory-sota)(?:\/|$)/,
    /CLAUDE(\.md)?$/,
    /^\.\/\.$/,
  ],
});
