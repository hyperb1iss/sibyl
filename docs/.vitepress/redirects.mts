import { access, mkdir, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import type { SiteConfig } from "vitepress";

/** Addresses that used to be pages, and the page that has their content. */
const MOVED: Record<string, string> = {
  "guide/self-hosting": "guide/installation",
  "guide/claude-code": "guide/mcp",
  "guide/mcp-configuration": "guide/mcp",
  "guide/setting-up-prompts": "guide/skills",
  "guide/agent-collaboration": "guide/working-with-agents",
  "guide/entity-types": "guide/knowledge-graph",
  "guide/project-organization": "guide/projects-and-tasks",
  "guide/task-management": "guide/projects-and-tasks",
  "guide/memory-workspace": "guide/web-app",
  "guide/storage-modes": "deployment/storage",
  "guide/why-surreal": "deployment/storage",
  "guide/migrating-from-falkor": "deployment/storage",
  "users/cli-setup": "guide/quick-start",
  "users/mcp-setup": "guide/mcp",
  "users/sharing-memory": "guide/sharing-memory",
  "users/bot-accounts": "guide/bot-accounts",
  "users/login": "guide/signing-in",
  "admin/installing": "deployment/kubernetes",
  "api/mcp-manage": "api/mcp-change-task",
  "api/mcp-crawl-docs": "guide/sources",
  "deployment/tilt-minikube": "deployment/kubernetes",

  "cli/add": "cli/memory",
  "cli/capture": "cli/memory",
  "cli/context": "cli/memory",
  "cli/entity": "cli/memory",
  "cli/explore": "cli/memory",
  "cli/recall": "cli/memory",
  "cli/reflect": "cli/memory",
  "cli/remember": "cli/memory",
  "cli/search": "cli/memory",
  "cli/show": "cli/memory",
  "cli/epic": "cli/tasks",
  "cli/session": "cli/memory",
  "cli/task-create": "cli/tasks",
  "cli/task-lifecycle": "cli/tasks",
  "cli/task-list": "cli/tasks",
  "cli/project": "cli/projects",
  "cli/archive": "cli/memory",
  "cli/brief": "cli/memory",
  "cli/docs": "cli/documents",
  "cli/export": "cli/documents",
  "cli/synthesis": "cli/documents",
  "cli/crawl": "cli/sources",
  "cli/auth": "cli/setup",
  "cli/doctor": "cli/setup",
  "cli/skill": "cli/setup",
  "cli/update": "cli/setup",
  "cli/docker": "cli/server",
  "cli/init": "cli/server",
  "cli/local": "cli/server",
  "cli/service": "cli/server",
  "cli/bot": "cli/organizations",
  "cli/org": "cli/organizations",
  "cli/team": "cli/organizations",
};

/** Sections of such a page that went somewhere else than the rest of it. */
const MOVED_SECTIONS: Record<string, Record<string, string>> = {
  "api/mcp-manage": {
    "#memory-corrections": "api/mcp-correct-memory",
    "#source-operations": "guide/sources",
  },
};

const exists = (path: string) =>
  access(path).then(
    () => true,
    () => false,
  );

/** GitHub Pages has no redirect rules, so each old address is a small page that forwards. */
export async function writeRedirects({ outDir, site }: SiteConfig): Promise<void> {
  for (const [from, to] of Object.entries(MOVED)) {
    const page = join(outDir, `${from}.html`);
    if (await exists(page)) throw new Error(`${from} is a page, so it cannot also be a redirect`);
    const sections = Object.entries(MOVED_SECTIONS[from] ?? {});
    for (const target of [to, ...sections.map(([, other]) => other)]) {
      if (!(await exists(join(outDir, `${target}.html`)))) {
        throw new Error(`${from} forwards to ${target}, which is not a page`);
      }
    }
    const url = `${site.base}${to}.html`;
    const others = Object.fromEntries(
      sections.map(([section, other]) => [section, `${site.base}${other}.html`]),
    );
    await mkdir(dirname(page), { recursive: true });
    await writeFile(
      page,
      `<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>This page has moved</title>
<link rel="canonical" href="${url}">
<meta name="robots" content="noindex">
<script>location.replace((${JSON.stringify(others)}[location.hash] ?? ${JSON.stringify(url)}) + location.hash)</script>
<meta http-equiv="refresh" content="0; url=${url}">
<p>This page has moved to <a href="${url}">${url}</a>.</p>
</html>
`,
    );
  }
}
