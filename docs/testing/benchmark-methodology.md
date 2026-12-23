# Benchmark Methodology

Sibyl has several evaluation commands, because a quick local check, a measurement of a running
server, and an offline baseline answer different questions. This page says what each command
measures, which thresholds a report must pass, and which results may be cited in public.

In this page, a **gate** is a check that fails when a saved report misses its thresholds, a
**receipt** is a committed JSON file that records the outcome of a gate, and a **ledger** is the
manifest that lists which results are citable.

## Recommended Order

1. `moon run bench-live -- --label native --metadata store=surreal`
2. `moon run bench-live-smoke`
3. `moon run core:bench-context -- --cases benchmarks/context_pack_cases.json --label retrieval-native`
4. `moon run bench-retrieval`
5. `uv run --with chromadb python benchmarks/longmemeval_bench.py /path/to/longmemeval.json --mode hybrid`

## What Each Command Measures

### `moon run bench-live`

This is the main benchmark of a running server.

- Talks to the live Sibyl API
- Uses the same CLI auth headers a local user would send
- Calls `/api/search` or the document-search (RAG) endpoints
- Uses the shared evaluation runner from `sibyl_core.evals`
- Writes timestamped JSON reports to `benchmarks/results/` by default
- Accepts `--label` and repeated `--metadata key=value` flags for saved artifacts

Use this when you want artifact-producing evidence about the current running stack.

### `moon run bench-live-smoke`

This is the fast live health guard.

- Talks to the live Sibyl API
- Stays read-only
- Checks response shape and basic filtered search behavior
- Enforces latency budgets only when you set `SIBYL_ASSERT_LIVE_LATENCY=1`
- Runs as pytest

It needs a Sibyl server with data on `localhost:3334` and a signed-in `sibyl` CLI. Every test is
skipped when search is unreachable or you are not signed in, so check that the tests ran before you
trust a green result.

### `moon run core:bench-context`

A context pack is the bundle of memories that Sibyl returns to an agent at the start of a task. This
command checks its quality.

- Talks to the live `/api/context/pack` endpoint
- With `--cases benchmarks/context_pack_cases.json`, runs eight fixed cases: coding handoff,
  personal memory, project recall, delegated recall, agent diary opt-in, private memory that must
  not leak, replacement of a stale decision, and source grounding. Without `--cases` it runs one
  built-in smoke case
- Measures pass rate, source grounding, facet order, mean/p95/max latency, token budget with the
  reported estimator margin, forbidden terms, and per-case leak signals
- Writes timestamped JSON reports under `.moon/cache/evals/` by default, in the shape the comparison
  and gate tools read
- Adds release metadata for retrieval mode, embedding provider/model/dimensions, tokenizer method,
  dataset name, corpus hash, auth manifest ID, commit, and live runtime mode
- Records p50/p95/max latency, estimated input/output tokens, full-context baseline estimate,
  embedding calls, and warning-only cost records

The nightly CI run first loads a fixed set of test data and passes
`.moon/cache/baseline-runtime-manifest.json` through `--auth-manifest`, so the benchmark signs in as
the user who owns that data. It runs the cases with `--repeat 20`. The report's `latency_p95_ms` is
computed across all repeats, and the gate requires `metadata.repeat_count = 20`. The benchmark
stamps `retrieval_mode=native`, and the label must carry that mode, for example
`--label retrieval-native`.

Use this when changing retrieval, source grounding, prompt hooks, policy checks, or context-pack
rendering.

### `moon run bench-retrieval`

This benchmark tests parts of the retrieval code on synthetic data.

- Runs retrieval helpers in-process
- Measures recency weighting, the merging of result lists, and small benchmark fixtures
- Does not measure the HTTP API of a running server

Use this to catch regressions while you change retrieval code. Do not cite it in public claims.

### `benchmarks/longmemeval_bench.py`

This is the offline baseline.

- Uses an ephemeral Chroma-backed index
- Replays LongMemEval data, for comparison with other systems that report offline numbers
- Does not touch the live graph or API
- Writes schema `longmemeval-offline-v2` artifacts with full `case_results` by default, including
  question IDs, question types, answer session IDs, ranked session IDs, and per-case metrics

Use this for offline comparison work, and label it clearly as such.

### `moon run bench-longmemeval-v2-official`

This runs Sibyl inside the official LongMemEval-V2 harness.

- Registers `sibyl_live_api` as a LongMemEval-V2 `Memory` backend.
- Stores trajectories (records of a web agent's steps) through `/api/memory/experience`.
- Gives each official memory instance its own Sibyl project.
- Requests context for the reader model from `/api/context/pack`.
- Leaves answer generation and scoring to the official harness.
- Supports `--plan-only`, which prepares the inputs and checks the run without model calls.

Use `moon run bench-longmemeval-v2-official-full` for actual scored runs. It adds the official
runtime dependencies, including `transformers` and `torch`, through `uv run --with` without making
them normal Sibyl application dependencies.

Use this for V2 full-suite work. A citable V2 result requires both `web` and `enterprise` domains at
the same tier, using the official reader and evaluator settings. See
[LongMemEval-V2](./longmemeval-v2.md) for the command sequence and requirements.

The committed `longmemeval_sibyl_{raw,hybrid}_20260513.json` and
`longmemeval_sibyl_{raw,hybrid}_rc1_20260610.json` artifacts under `benchmarks/results/ai-memory/`
are full `longmemeval-offline-v2` outputs kept as offline component baselines. Re-run the benchmark
before using those numbers for a release candidate.

`benchmarks/results/ai-memory/manifest.json` lists which AI memory benchmark artifacts are citable
and which suites are only planned. `moon run bench-gate` checks the manifest against the full JSON
artifacts, or against committed manifests of artifacts that are archived elsewhere.

The manifest uses schema `sibyl-ai-memory-benchmark-ledger-v2`. In addition to citable and planned
rows, it contains:

- `gate_contracts`: the blocking, warning-only, and planned release gates that a receipt must
  satisfy before a claim can move into public docs
- `history`: the directory of past summaries that nightly and weekly runs compare against. Files
  there are never changed

A warning-only gate still requires evidence. It becomes blocking only after the manifest has enough
citable baselines to compare against.

The documentation claim check writes `benchmarks/results/ai-memory/doc-claim-receipt.json` with
schema `sibyl-doc-claim-receipt-v1`. It treats retrieval recall, QA accuracy, LongMemEval-V2 LAFS
Gain (that benchmark's official leaderboard metric), cost and latency, local-embedding runs, and
self-reported citation usage as separate kinds of evidence. Docs may cite one of them only when the
matching manifest contract has a citable receipt, or when the text labels it as planned,
warning-only, approval-bound, or deferred. Cost records use the accounting field
`estimated_total_usd`; the cost-latency gate stays warning-only until the ledger has enough citable
baselines to detect a regression.

## Threshold Gates

Saved runtime artifacts should go through `moon run bench-gate -- <report.json>` before they count
as acceptance evidence.

A profile is a named set of thresholds. The default `acceptance` profile enforces:

- `success@5 >= 0.40`
- `ndcg@10 >= 0.30`
- `mrr >= 0.25`
- `latency_ms <= 3000`

The lighter `smoke` profile checks only:

- `success@5 >= 0.20`
- `latency_ms <= 3000`

The `context-pack` profile applies to reports from `core:bench-context`:

- `pass_rate >= 1.00`
- `latency_p95_ms <= 1000`
- `source_metadata_coverage >= 1.00`
- `facet_order_match_rate >= 1.00`
- `leak_count <= 0`
- `forbidden_term_matches <= 0`

It also requires citable release metadata:

- `metadata.retrieval_mode` is `native`
- `metadata.embedding_provider`, `metadata.embedding_model`, `metadata.embedding_dimensions`, and
  `metadata.embedding_cache_namespace`
- `metadata.tokenizer_estimate_method`
- `metadata.dataset_name` and `metadata.corpus_hash`
- `metadata.repeat_count`, `metadata.auth_manifest_id`, `metadata.sibyl_commit`, and
  `metadata.runtime_mode`
- `label` includes the retrieval mode, so that charts do not mix incompatible runs

New citable context-pack and AI-memory receipts must also pass `--require-accounting`. The
accounting block uses schema `sibyl-eval-accounting-v1` and records p50/p95 latency, token
estimates, full-context baseline estimate, embedding calls, embedding cost, reader cost, judge cost,
and total estimated cost. Cost regression is warning-only until the ledger has two citable baselines
for the same lane.

The write-path integrity gate checks that Sibyl's automatic processes do not store invented,
circular, or worthless memories. It is blocking. It writes
`benchmarks/results/ai-memory/write-path-integrity-receipt.json` with schema
`sibyl-write-path-integrity-receipt-v1`, and `moon run bench-gate` requires
`hallucinated_fact_count = 0`, `self_referential_write_count = 0`, and `low_signal_write_count = 0`
from that receipt. The fixtures cover extraction, the choice of source memories for background
consolidation, reflection, and consolidation itself.

The forgetting gate, which is also blocking, writes
`benchmarks/results/ai-memory/forgetting-receipt.json` with schema `sibyl-forgetting-receipt-v2`.
How strongly a memory resists being forgotten depends on how it was used:

- A citation (`last_used_at`) is the strongest signal and resets the memory's age.
- Being shown to an agent (`last_recalled_at`) only slows its aging.
- The older `last_accessed_at` field still counts, but a citation timestamp takes precedence over
  it.

Public claims must keep cited, exposed-only, and untouched memories separate. Citation usage is
self-reported by the agent or client and means "this memory informed an answer". It does not measure
whether the memory improved the outcome.

`leak_count` counts leaked memories per case. Matches on forbidden items and on forbidden terms are
reported separately, and the summary uses the larger of the two counts for each case, so that one
leaked memory is not counted twice.

The context threshold on the standard CI runner is `latency_p95_ms <= 1000` across 20 repeats of the
fixed cases. Change that number only with a saved report that shows the new number holds.

When a project filter keeps only a small part of the data, results that only vector search found are
ranked lower. Sibyl estimates that part as one divided by the number of projects the caller can
read, and the rule applies below 10%.

Use `--require-metadata store=surreal` or other metadata filters when you need to prove which stack
produced the artifact. Use `--min-metric` and `--max-metric` to tighten a gate for a specific run
without forking the script.

Use `--baseline <report.json>` to make the gate fail on absolute regressions against a saved
baseline report. By default, the comparison uses the selected profile's metrics and allows zero
regression. Narrow the comparison with `--baseline-metric <metric>` and allow known measurement
noise only by naming it explicitly with `--max-regression <metric>=<amount>`. Custom baseline
metrics must have a known direction or a suffix that means lower is better, such as `_ms`,
`_seconds`, `_count`, `_chars`, or `_tokens`. The gate fails on any other name.

Use `moon run bench-compare-reports -- <baseline.json> <candidate.json>` to print a comparison
table. It includes accuracy, p50, p95, token estimate, embedding calls, estimated cost, and
accounting schema for every row.

## Product Gates

Release claims about features have their own gates, in addition to the package test suites.

`moon run synthesis-gate` checks synthesis, the feature that writes documents from stored memories.
It runs selected `sibyl-core` tests, which require source IDs for every section, no memories from
scopes the reader cannot see, a report of unresolved gaps, and a record of where the document and
any memory saved from it came from. Saved synthesis artifacts that support a release note belong
under `benchmarks/results/synthesis/`; local scratch artifacts can use
`.moon/cache/evals/synthesis/`.

`moon run adapter-ingest-gate` checks the import of external sources, such as mailboxes. It runs
tests that require stable adapter identity, imports that can resume, correct removal of duplicates,
enforcement of private scope, and metadata that keeps the original source. Saved receipts or import
manifests that support a release note belong under `benchmarks/results/source-ingest/`; local
scratch artifacts can use `.moon/cache/evals/source-ingest/`.

`benchmarks/context_pack_cases.json` carries the frozen context-pack case suite plus the gate
metadata for the default release run. Local reports from `core:bench-context` are written under
`.moon/cache/evals/`; promoted release artifacts should be copied to
`benchmarks/results/context-pack/` and then gated with
`moon run bench-gate -- <report.json> --profile context-pack`.

`benchmarks/golden_context_retrieval_dataset.json` holds one set of labels for both the retrieval
and the context-pack fixtures. It defines fixed document IDs, graded relevant results, items that
must never appear, and context labels per case. The loader in `sibyl_core.evals` validates the
schema, document references, and fixture hashes.

## Reporting Rules

- Lead with `bench-live` when describing Sibyl's current runtime behavior.
- Treat `bench-live-smoke` as a health check. Do not cite it as benchmark evidence.
- Treat `core:bench-context` as a blocking context-quality check for retrieval and policy changes.
- Treat offline baselines as directional. Do not present them as production latency or runtime
  quality claims.
- Keep the artifact JSON from `bench-live` whenever you cite a number in docs or PRs.
- For AI memory benchmark and competitor claims, keep full raw artifacts plus overall metrics,
  per-slice metrics, corpus or dataset version, command, commit, runtime mode, and caveats.
- If a full artifact is too large for git, keep a committed external archive manifest with the
  archive location, digest, expiry, verification receipt, gate receipt, and exact summary fields.
- If the live stack or auth context is unavailable, say so explicitly instead of substituting an
  offline result.

## AI Memory Benchmark Result Records

External AI memory benchmarks need stricter evidence than local smoke checks. Any LOCOMO, RULER,
Mem0, Zep, LangMem, or similar result that appears in public docs must have a full result record
rather than a headline score alone.

Store new artifacts under `benchmarks/results/ai-memory/` unless the suite requires a larger archive
outside git. If an artifact is too large to commit, commit a small manifest that names the archive
location, content hash, suite version, command, commit, runtime mode, and result summary.

Gate every new citable AI-memory artifact before it enters the release ledger:

```bash
moon run bench-gate -- benchmarks/results/ai-memory/<artifact>.json --profile ai-memory
```

Required record fields:

- suite name, suite version or commit, dataset name, split, and preprocessing notes
- Sibyl commit, runtime mode, graph engine, store, auth scope, and seeded corpus or import manifest
- embedding model, dimensions, index settings, generation model if used, tokenizer, and context
  budget
- exact command, environment variables that affect behavior, and timeout settings
- overall metrics and the complete per-slice table
- per-case result records with answer IDs, ranked result IDs, and case metrics
- ingestion time, query latency, p50/p95 latency, token estimates, embedding call count,
  warning-only cost estimate, timeout count, error count, and skipped-case count when available
- competitor version, hosted/self-hosted mode, ingestion path, and tuning when the result compares
  against another memory product
- claim boundary: what the result supports and what stays unproven

`moon run bench-gate` with no report argument gates the committed
`benchmarks/results/ai-memory/manifest.json` ledger, every citable artifact it names, and each
manifest `no_regression` baseline comparison. Use
`moon run bench-gate -- <artifact>.json --profile ai-memory --baseline <baseline>.json` for a single
uncommitted artifact that needs the same no-regression policy.

The canonical ledger for which rows are citable is `benchmarks/results/ai-memory/manifest.json`. If
a benchmark suite is missing from that ledger, add it there before citing the result anywhere else.

## Suggested PR Notes

- Runtime evidence: artifact path from `benchmarks/results/`
- Smoke evidence: `moon run bench-live-smoke`
- Offline evidence, if relevant: `moon run bench-retrieval` or `longmemeval_bench.py`

## Deployment Comparison Flow

To compare two SurrealDB deployments (or validate a restore) on the same graph data:

1. Export a manifest archive from the source with
   `sibyld migrate export --org-id <org> --output /tmp/migration.tar.gz`
2. Check the archive on the target with `sibyld migrate check /tmp/migration.tar.gz`, preview the
   import by adding `--dry-run`, then import it:

   ```bash
   sibyld migrate import /tmp/migration.tar.gz \
     --source-type surreal-archive --target-mode surreal
   ```

3. Run `moon run bench-live -- --label <deployment> --metadata deployment=<deployment>` against each
   stack
4. Compare the saved artifacts with
   `uv run python benchmarks/compare_eval_reports.py <baseline.json> <candidate.json>`

Run `moon run chaos-archive -- /tmp/migration.tar.gz` to confirm that the validator rejects damaged
archives. It works on altered copies of the archive with wrong checksums, graph counts, or
organization IDs.
