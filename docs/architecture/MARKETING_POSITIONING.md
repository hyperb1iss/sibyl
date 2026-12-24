---
title: Marketing Positioning
description: The positioning spine every Sibyl surface inherits across repo, docs, and sibyl.ist
---

# Marketing Positioning

This is the single source of truth for how Sibyl positions itself. Every public surface (the GitHub
README, the VitePress docs home, the sibyl.ist landing site, social and meta tags) renders the same
spine in its own length. Not identical copy. One story.

When a surface disagrees with this document, the surface is wrong. When this document disagrees with
reality, this document is wrong. Fix it here first, then propagate.

Validation snapshot: **2026-05-30**, against the competitive site survey in
`sibyl.ist/docs/research/sites/` (eleven competitors across four clusters) and our own benchmark and
license sources.

---

## The Spine

Six elements. Every surface inherits these and nothing contradicts them.

### 1. The tagline and what it means

**collective intelligence**

Sibyl is the central hivemind for a team of agents that are nothing alike. Not one person's agents:
the whole team's. Claude Code, Codex, OpenCode, Cursor and the ones people build share what they
learn, ask each other questions and hand off work, in real time, on hardware the team controls.

The standard line under the tagline: _"One hivemind for your whole team's agents."_

Where it goes: anywhere someone meets Sibyl for the first time. The GitHub README and repo card, the
docs home, sibyl.ist, share images, sign-in, setup, and the installer and server banners. It stays
out of the app's everyday chrome, where a tagline is just noise.

"Hivemind" is said warmly and from the reader's side. Don't write the agents as a "they" who know
everything: the site tried _"tell one agent. they all know."_ first, and it read as ominous. Say
what the reader's team gets, and let it be funny.

### 2. The category phrase and the wedge

**cross-agent memory**, and **one self-hostable knowledge graph shared across every agent your team
runs.**

The tagline says why; this says what, in words people search for. "Cross-agent memory" goes in the
README's opening, meta descriptions and body copy. Graphon's funded PR is pushing "relational
memory" as the category term, so a distinct phrase keeps Sibyl from reading as a clone of a
better-funded thing. Do not drift to "persistent memory," "AI memory," or "memory layer" as the lead
term. Those are the crowded category words every competitor already shares.

The wedge is the position the survey found undefended. Mem0 and Zep sell single-app memory. Letta is
leaving memory for coding agents. Mastra treats memory as module four of five. Cognee and Graphon
lean enterprise infra. Nobody markets one graph shared across different people's different agents.

Site hero, since December 2026: _"every agent gets the memo."_, with the hivemind line under it.

### 3. The how: the moat rivals cannot copy

**It lives in the CLI. If your agent can run a shell command, it already speaks Sibyl.**

Every competitor is API-first, SDK-first, or MCP-first. Sibyl is shell-first. The CLI is the
interaction surface. MCP is available for clients that prefer it, but the depth lives in the CLI.
This is the "codemode" angle: the industry is moving toward agents executing code that calls tools
rather than calling tools directly (Cloudflare Code Mode, Anthropic's code-execution-with-MCP), and
an agent's most native capability is running shell commands.

This is structural, not cosmetic. A rival cannot copy "shell-native" without rebuilding their
product around the terminal. It is the _how_ underneath the wedge: the reason "every agent" is
literally true rather than aspirational.

Positioning weight: this is the **how**, not the headline. The hero stays on the tagline. Codemode
shows up one layer down (the subhead, a feature pillar, the README lede). It is the proof that the
wedge is real, not the first thing a visitor reads.

### 4. The flank: self-host free, the whole system

**Self-host the whole system, free. No capability paywall. Apache-2.0.**

Self-hosting is the cluster's open flank, and it is wide open. Zep deprecated Community Edition
(April 2025); Mem0 paywalls the graph at $249/mo; Supermemory paywalls self-host at $399/mo;
Honcho's "open source core" has no self-host docs; Graphon is demo-gated. Every funded rival
abandoned or paywalled the audience that wants to run their own memory. Sibyl runs the full system
on a laptop, a Pi, or a $15 cloud box, with every feature.

State the license accurately. **Everything Sibyl ships is Apache-2.0**: the server (`apps/api`), the
CLI (`apps/cli`), the core library (`packages/python/sibyl-core`), and the internal `apps/e2e`
harness all declare `Apache-2.0`. One permissive license across the whole tree — no copyleft, no
SDK-vs-server split — so a developer can self-host the server, script the CLI, or import the core
with no AGPL objection to clear.

**Do not lead with "more open source" as the differentiator.** The field is permissive too (Cognee
is Apache-2.0, Hindsight is MIT), so "open" is table stakes, not a wedge. The ownable claim is the
one no funded rival makes: **self-host the whole system free, with no capability paywall** — every
feature on a laptop, not a stripped community edition. That is what separates Sibyl from the rivals
who paywalled or killed self-hosting. (Relicensed from AGPL-3.0 to Apache-2.0 on 2026-05-31 to
remove the enterprise adoption objection; the anti-strip-mining lever stays available later via
dual-licensing if it is ever needed.)

**The opening hook: the memory land-grab inversion.** In 2026 every app added memory, and the funded
ones now import each other's (Gemini imports ChatGPT chats and memory; Mistral's Le Chat imports
ChatGPT memories). That memory is built to capture the user, not serve them. Sibyl's surfaces open
on the inversion: every app wants to remember you, Sibyl is the one where the memory works _for_ you
and stays yours. This is the emotional rendering of the flank. It follows the team story on the
README and opens the docs home's first section. Do NOT open any surface on the genre's "sessions
start cold / your AI forgets" trope: it is single-app framing Mem0 and Zep already own, and our
closest rival (Hindsight) opens with it verbatim. Lead with a team of different agents that share
one mind, then sovereignty.

### 5. The proof: no number until a current run earns one

**No public benchmark number today.** The pre-1.0 LongMemEval-S headline (run `26304777971`, sha
`36032a25`) has been withdrawn. Its receipt stays in the benchmark history, but no surface cites it.

Exact, reproducible numbers are still our credibility moat _and_ our biggest discipline risk. The
category is in a trust crisis: MemPalace immolated its credibility overclaiming 100%, and Mem0 and
Zep are in a public benchmark mud-fight. Being the site whose numbers are exact, caveated, and
reproducible is a real wedge, and a withdrawn number that lingers on one surface throws that away.

Until a new run is promoted, the proof is the method: live API path, per-question physical tenant
isolation, strict multi-answer recall, no LLM in the retrieval path. See
[`docs/testing/longmemeval.md`](../testing/longmemeval.md).

Rules for every benchmark mention:

1. **Live run first.** A number appears on a surface only when it meets the bar
   [`docs/testing/longmemeval.md`](../testing/longmemeval.md) sets: a live full run on a current
   release passes `moon run bench-gate`, and `benchmarks/results/ai-memory/manifest.json` lists its
   artifact as citable. The doc claim gate must pass too. A citable manifest entry alone does not
   qualify: the pre-1.0 offline baselines the manifest still lists as citable ran on an offline
   component runner, not the live API path, so no surface cites them. When a run is promoted,
   propagate it to every surface in the same change.
2. **One run.** Every surface cites the same run.
3. **Never round up.** Report the exact value. The precision is the honesty signal.
4. **Always carry the caveat.** `hit@k` and strict `recall@k` measure different things, and
   retrieval recall is a different axis from end-to-end QA accuracy. The retrieval-vs-QA distinction
   travels with the number, every time. See
   [`ai-memory-landscape.md`](../testing/ai-memory-landscape.md).
5. **Name the honest gaps.** No citable retrieval number yet, no published QA-accuracy number, no
   citable LongMemEval-V2 score, no LOCOMO or BEAM numbers, and a LongMemEval-S live eval that runs
   on OpenAI embeddings. Stating them is the asset, not the liability.

### 6. The character

**Built in the open, solo, dark neon. We build Sibyl with Sibyl.**

We cannot fake enterprise logos or "90,000+ developers." The honest assets read as _more_
trustworthy to a senior developer burned by hype: a live GitHub star count, an agent-compatibility
grid (Claude Code, Codex, OpenCode, Cursor), a working quickstart, the flat, loud Hex identity that
signals built-by-agent-developers-for-agent-developers, and the solo-founder-in-the-open story. The
design bar to clear is Honcho (8/10, dark, neon). Win on craft and honesty: the two axes the funded
field left open.

---

## What Sibyl is, and is not

The survey treats Sibyl as a pure memory product and even suggests saying "we are just memory, not a
framework." That is half right. Memory is the **wedge** because it is sharp and ownable. But Sibyl
is genuinely more: task workflow, source-grounded synthesis, source ingestion, a real web UI, scoped
multi-tenancy.

The stance: **lead with the team's agents working together.** Memory, messages and tasks are the
three ways they do it, and each is worth showing. Shared memory gets you in the door. The breadth
beyond that (synthesis, sources, admin) is the reason you stay: do not lead with it, since it
dilutes the story into "another platform", and do not hide it.

### Why agents talk to each other

Memory explains itself. Messages do not: a reader's first question is what one agent could want from
another. Answer it before showing a command, with the four things people already want from each
other: a second pair of eyes, an answer somebody else has, something that has to happen first, and
somebody to take over.

Then tell one story from start to finish, with three people on three different agents, where the
talk turns into memory: ask, answer, decide, hand over, and an agent that was not there finds the
decision later. The README tells it about an orders migration, and the messages and search
screenshots show the same one. Reuse it.

That story is also how the memory loop is told: look it up, ask, do the work, save what took effort.
The loop belongs to the team, so it gets no second section about one agent on its own.

- **The claim is the join.** Message boards for agents exist. Vercel Board, released in November
  2026, has channels, threads and tasks, and no shared memory. Ours sits beside the memory and the
  tasks, so a decision made in a thread can be recalled, and a handoff is a real task.
- **"Message board" explains, it does not lead.** Use it in body copy. The headline stays on the
  team.
- **Say "information, never an order"** wherever agents answer each other. It is the first worry a
  careful reader has.
- **Do not claim mileage.** No team has used the messages at length yet. Until one has, describe
  what they do, and never write "this is how our team works".

### The short lists

- **Is:** collective intelligence, cross-agent memory, agent-to-agent messages, a knowledge graph, a
  memory loop, a task workflow, self-hostable, shell-native, source-preserving, graph-native
  (SurrealDB unifies graph, vector, full-text, and traversal).
- **Is not:** a coding agent (we serve them), an agent framework (we are the memory layer under
  one), a lock-in cloud (self-host any day, export is one command), a vector DB with a wrapper (the
  graph is the substrate).

---

## Surface-by-surface rendering

Each surface renders the spine at its own length. The wedge and the phrase are constant; the detail
scales.

| Surface                     | Lead                                                                | Carries                                                |
| --------------------------- | ------------------------------------------------------------------- | ------------------------------------------------------ |
| **sibyl.ist hero**          | "every agent gets the memo.", with the hivemind line as the subhead | the install command, the current release               |
| **GitHub README**           | the tagline art, then the team of different agents                  | cross-agent memory, quickstart, "What You Get" breadth |
| **VitePress docs home**     | the tagline as `hero.name`, the hivemind line under it              | who the memory works for, the loop, quickstart         |
| **Meta / OG / keywords**    | tagline in the title, "cross-agent memory" first in the description | self-hosted, the agent names                           |
| **Repo card, share images** | the tagline and the hive: six different agents around the logo      | "free, and yours to host"                              |
| **App sign-in and setup**   | the tagline                                                         | nothing else                                           |
| **Social / launch**         | the hive, solo-in-the-open                                          | screenshots, the graph, the star count                 |

Consistency checklist before any launch surface ships:

- [ ] Leads with collective intelligence for a team's agents, not "persistent memory."
- [ ] Does NOT open on the "sessions start cold / your AI forgets" trope; opens on a team of
      different agents, or on the land-grab sovereignty inversion.
- [ ] Uses "cross-agent memory" as the category phrase, in the description or body.
- [ ] Carries no benchmark number unless a live full run on a current release passed
      `moon run bench-gate` and the manifest lists it as citable, and any number it does carry keeps
      the retrieval-vs-QA caveat.
- [ ] License stated accurately: Apache-2.0 across the whole tree (server, CLI, core).
- [ ] Self-host-free flank is loud, not buried.
- [ ] Codemode / shell-native present as the how, not the headline.

---

## Competitive context (why the spine is shaped this way)

Full survey: `sibyl.ist/docs/research/sites/`, a synthesis plus four cluster audits. The
load-bearing findings:

- **The wedge is undefended.** Four independent competitor sweeps converged on the same gap: nobody
  owns "one graph shared across every agent." Strongest signal competitive research gives. Do not
  second-guess the wedge.
- **Self-hosting is the open flank.** Every funded rival paywalled or killed it.
- **The benchmark category is in a trust crisis.** MemPalace is the cautionary tale: it overclaimed
  100%, the community tore it apart in 48 hours, and it walked the number back. Honest, exact,
  caveated numbers are counter-positioned against the whole field.
- **The design bar is Honcho (8/10, dark neon).** Match it on craft. Dark neon is free
  differentiation, because every funded rival runs safe light-mode SaaS.
- **We will not out-distribute the funded teams.** Mem0 is AWS's exclusive Agent SDK memory partner;
  Mastra raised $35M; Cognee €7.5M; Graphon $8.3M seed. The site must convert hard the visitors it
  gets. Craft and honesty are the axes a bootstrap can take to 10/10.

The funded competitors win on reach. We win on craft, honesty, the undefended wedge, and the one
thing none of them can copy without rebuilding: it runs in the shell every agent already speaks.
