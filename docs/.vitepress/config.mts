import { defineConfig } from "vitepress";
import llmstxt from "vitepress-plugin-llms";
import { writeRedirects } from "./redirects.mts";

// Crawlers need absolute URLs for og:image and og:url; `base` does not apply to head tags.
const SITE_URL = "https://hyperb1iss.github.io/sibyl/";
const SOCIAL_TITLE = "Sibyl: collective intelligence for your whole team of agents";
const SOCIAL_DESCRIPTION =
  "Cross-agent memory you host yourself. Claude Code, Codex, OpenCode, Cursor and the agents you build share what they learn, ask each other questions and hand off work.";
const SOCIAL_IMAGE = `${SITE_URL}og-image.png`;
const SOCIAL_IMAGE_ALT =
  "The Sibyl logo in the middle of six colored hexagons: Claude Code, Codex, Cursor, OpenCode, the agents you build and your team's agents.";

const SERVER = [
  {
    text: "Set It Up",
    items: [
      { text: "Choose a Setup", link: "/deployment/" },
      { text: "Kubernetes", link: "/deployment/kubernetes" },
      { text: "One Host with Ansible", link: "/deployment/ansible" },
      { text: "Single Sign-On", link: "/deployment/single-sign-on" },
      { text: "Docker Compose", link: "/deployment/docker-compose" },
    ],
  },
  {
    text: "Look After It",
    items: [
      { text: "People and Invitations", link: "/admin/inviting-users" },
      { text: "Back Up and Restore", link: "/admin/backup-restore" },
      { text: "Monitoring", link: "/deployment/monitoring" },
      { text: "Audit Log", link: "/admin/audit-log" },
      { text: "Break-Glass Access", link: "/admin/break-glass" },
      { text: "SurrealDB 4.0 Upgrade", link: "/deployment/surrealdb-4-upgrade" },
      { text: "Troubleshooting", link: "/deployment/troubleshooting" },
    ],
  },
  {
    text: "Reference",
    items: [
      { text: "Settings", link: "/deployment/environment" },
      { text: "Helm Chart", link: "/deployment/helm-chart" },
      { text: "Storage", link: "/deployment/storage" },
    ],
  },
];

const UNDER_THE_HOOD = [
  {
    text: "Under the Hood",
    items: [{ text: "How Recall Works", link: "/architecture/retrieval-system" }],
  },
  {
    text: "Benchmarks",
    items: [
      { text: "Overview", link: "/testing/" },
      { text: "Methodology", link: "/testing/benchmark-methodology" },
      { text: "LongMemEval-S", link: "/testing/longmemeval" },
      { text: "LongMemEval-V2", link: "/testing/longmemeval-v2" },
      { text: "AI Memory Landscape", link: "/testing/ai-memory-landscape" },
    ],
  },
  {
    text: "Maintainers",
    items: [{ text: "Release Runbook", link: "/admin/releasing" }],
  },
];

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
    "SCREENSHOTS.md",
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
      { text: "Guide", link: "/guide/", activeMatch: "^/guide/" },
      { text: "Command Line", link: "/cli/", activeMatch: "^/cli/" },
      { text: "API", link: "/api/", activeMatch: "^/api/" },
      {
        text: "Run a Server",
        link: "/deployment/",
        activeMatch: "^/(deployment|admin/(?!releasing))",
      },
      {
        text: "Under the Hood",
        link: "/architecture/retrieval-system",
        activeMatch: "^/(architecture|testing|admin/releasing)",
      },
    ],

    sidebar: {
      "/guide/": [
        {
          text: "Start Here",
          items: [
            { text: "What Sibyl Is", link: "/guide/" },
            { text: "Quick Start", link: "/guide/quick-start" },
            { text: "Installation", link: "/guide/installation" },
            { text: "The Memory Loop", link: "/guide/memory-loop" },
          ],
        },
        {
          text: "With Your Agents",
          items: [
            { text: "Working with Agents", link: "/guide/working-with-agents" },
            { text: "Skill, Hook and Instructions", link: "/guide/skills" },
            { text: "MCP Clients", link: "/guide/mcp" },
            { text: "Agents Talking: sibylnet", link: "/guide/sibylnet" },
            { text: "Bot Accounts", link: "/guide/bot-accounts" },
          ],
        },
        {
          text: "Memory",
          items: [
            { text: "Capturing Knowledge", link: "/guide/capturing-knowledge" },
            { text: "Finding It Again", link: "/guide/semantic-search" },
            { text: "Who Can Read It", link: "/guide/sharing-memory" },
            { text: "The Knowledge Graph", link: "/guide/knowledge-graph" },
          ],
        },
        {
          text: "Work",
          items: [
            { text: "Projects and Tasks", link: "/guide/projects-and-tasks" },
            { text: "The Web App", link: "/guide/web-app" },
            { text: "Outside Sources", link: "/guide/sources" },
            { text: "Synthesis", link: "/guide/synthesis" },
            { text: "A Team Knowledge Repository", link: "/guide/knowledge-repository" },
          ],
        },
        {
          text: "Your Account",
          items: [
            { text: "Signing In", link: "/guide/signing-in" },
            { text: "Organizations and Teams", link: "/guide/multi-tenancy" },
          ],
        },
      ],
      "/cli/": [
        {
          text: "Command Line",
          items: [
            { text: "Find a Command", link: "/cli/" },
            { text: "Memory", link: "/cli/memory" },
            { text: "Tasks", link: "/cli/tasks" },
            { text: "Projects", link: "/cli/projects" },
            { text: "Documents", link: "/cli/documents" },
          ],
        },
        {
          text: "Bring Things In",
          items: [
            { text: "Agent Memories", link: "/cli/ingest" },
            { text: "Sources", link: "/cli/sources" },
            { text: "Migrate to a Team", link: "/cli/migrate" },
          ],
        },
        {
          text: "This Machine",
          items: [
            { text: "Setup", link: "/cli/setup" },
            { text: "Run a Server", link: "/cli/server" },
            { text: "Pending Writes", link: "/cli/pending-writes" },
          ],
        },
        {
          text: "People",
          items: [{ text: "Organizations", link: "/cli/organizations" }],
        },
      ],
      "/api/": [
        { text: "Overview", link: "/api/" },
        {
          text: "Authentication",
          items: [
            { text: "API Keys", link: "/api/auth-api-keys" },
            { text: "Sessions", link: "/api/auth-jwt" },
            { text: "Roles and Permissions", link: "/api/auth-authorization" },
          ],
        },
        {
          text: "MCP Tools",
          items: [
            { text: "context", link: "/api/mcp-context" },
            { text: "remember", link: "/api/mcp-remember" },
            { text: "reflect", link: "/api/mcp-reflect" },
            { text: "search", link: "/api/mcp-search" },
            { text: "explore", link: "/api/mcp-explore" },
            { text: "expand and slice", link: "/api/mcp-traverse" },
            { text: "add", link: "/api/mcp-add" },
            { text: "change and analyze tasks", link: "/api/mcp-change-task" },
            { text: "correct and cite", link: "/api/mcp-correct-memory" },
            { text: "crawl_docs", link: "/api/mcp-crawl-docs" },
            { text: "messages", link: "/api/mcp-messages" },
            { text: "synthesis", link: "/api/mcp-synthesis" },
            { text: "logs", link: "/api/mcp-logs" },
          ],
        },
        {
          text: "REST",
          items: [
            { text: "Memory", link: "/api/rest-memory" },
            { text: "Search", link: "/api/rest-search" },
            { text: "Tasks", link: "/api/rest-tasks" },
            { text: "Projects", link: "/api/rest-projects" },
            { text: "Entities", link: "/api/rest-entities" },
            { text: "Synthesis", link: "/api/rest-synthesis" },
          ],
        },
      ],
      "/deployment/": SERVER,
      "/admin/": SERVER,
      "/admin/releasing": UNDER_THE_HOOD,
      "/architecture/": UNDER_THE_HOOD,
      "/testing/": UNDER_THE_HOOD,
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

  // Examples link to a server on the reader's own machine.
  ignoreDeadLinks: [/^http:\/\/localhost/],

  buildEnd: writeRedirects,
});
