---
title: Benchmark Methodology
description:
  Every Sibyl eval command, the thresholds a report must pass, and the rules for citing it
---

# Benchmark Methodology

Use this page to choose an eval, run it, and decide what its result may support. It is for people
who change Sibyl's retrieval or publish a number about it. Run the commands from the root of a
[development checkout](https://github.com/hyperb1iss/sibyl/blob/main/CONTRIBUTING.md).

| Command                       | What it measures                                                                            | Needs a running server | Use it for                                                               |
| ----------------------------- | ------------------------------------------------------------------------------------------- | ---------------------- | ------------------------------------------------------------------------ |
| `moon run bench-retrieval`    | Parts of the retrieval code, on synthetic data                                              | no                     | A quick check while you edit                                             |
| `moon run bench-live-smoke`   | Response shape and filtered search                                                          | yes                    | A health check                                                           |
| `moon run core:bench-context` | The context Sibyl assembles for an agent, on eight fixed cases                              | yes                    | Retrieval and policy changes                                             |
| `moon run bench-live`         | Search quality and latency through the API                                                  | yes                    | Evidence about the running stack                                         |
| `longmemeval_bench.py`        | LongMemEval-S replayed through a Chroma index, without the Sibyl API                        | no                     | An offline baseline                                                      |
| LongMemEval-S in CI           | A 25-question sample on schedule and on request. All 500 questions on Sundays or on request | it starts one          | The 500-question run is the only basis for a public LongMemEval-S number |
| LongMemEval-V2                | The official harness for the work of web agents                                             | yes                    | See [LongMemEval-V2](./longmemeval-v2.md)                                |

Three words recur. A **gate** is a check that fails when a report misses its thresholds. A
**receipt** is a committed JSON file that records the outcome of a gate. The **ledger** is
`benchmarks/results/ai-memory/manifest.json`, the list of results that may be cited.

## Run an Eval

For a retrieval change, start with the check that needs no server:

```bash
moon run bench-retrieval
moon run bench-live-smoke
moon run core:bench-context -- --cases benchmarks/context_pack_cases.json --label retrieval-native
moon run bench-live -- --label native --metadata store=surreal
```

The last three talk to the server on `localhost:3334` and sign in as your `sibyl` CLI does. Then
[gate the saved report](#gate-a-report) and [compare it](#compare-two-reports) with the one from
before your change.

### Live Smoke Test

`moon run bench-live-smoke` runs as pytest and only reads. It checks response shape and basic
filtered search.

- It needs a server with data in it, and a signed-in CLI.
- Every test is **skipped** when search is unreachable or you are not signed in. Check that the
  tests ran before you trust a green result.
- It enforces latency budgets only when you set `SIBYL_ASSERT_LIVE_LATENCY=1`.

### Context Packs

A context pack is the bundle of memories an agent gets at the start of a task.
`moon run core:bench-context` asks `/api/context/pack` for one per case, and scores the pass rate,
source grounding, the order of the sections, latency, the token budget, forbidden terms, and leaks.

- **Pass `--cases benchmarks/context_pack_cases.json`.** Without it, the command runs one built-in
  smoke case. The file has eight: coding handoff, personal memory, project recall, delegated recall,
  agent diary opt-in, private memory that must not leak, replacement of a stale decision, and source
  grounding.
- The label must contain the retrieval mode, for example `--label retrieval-native`, or the gate
  rejects the report.
- Reports are saved in `.moon/cache/evals/`. Copy a report that supports a release to
  `benchmarks/results/context-pack/`.
- The nightly CI run loads fixed test data, signs in as its owner with `--auth-manifest`, and runs
  the cases with `--repeat 20`.

`benchmarks/golden_context_retrieval_dataset.json` holds the labels that the retrieval and
context-pack fixtures share: fixed document IDs, graded relevant results, and items that must never
appear. The loader in `sibyl_core.evals` validates it.

### Live Search

`moon run bench-live` sends queries to `/api/search`, or to document search with `--search-type`. It
writes a report with a timestamp to `benchmarks/results/`. Use `--label` and repeated
`--metadata key=value` to record what you ran.

### Offline Baseline

```bash
uv run --with chromadb python benchmarks/longmemeval_bench.py /path/to/longmemeval.json --mode hybrid
```

This replays LongMemEval-S through a temporary Chroma index. It does not touch the graph or the API,
so label its result as an offline baseline. The reports use schema `longmemeval-offline-v2` and hold
every question with its ranked results.

The ledger lists four of these reports, from May and June 2026
(`longmemeval_sibyl_{raw,hybrid}_20260513.json` and
`longmemeval_sibyl_{raw,hybrid}_rc1_20260610.json`), as component baselines. Run the benchmark again
before you use such a number for a release.

## Gate a Report

A saved report counts as evidence only after it passes a gate:

```bash
moon run bench-gate -- <report.json> --profile acceptance
```

A profile is a named set of thresholds:

| Profile                | For                              | Thresholds                                                                                                                                                                                 |
| ---------------------- | -------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `smoke`                | A quick check                    | `success@5` at least 0.20, `latency_ms` at most 3000                                                                                                                                       |
| `acceptance` (default) | `bench-live`                     | `success@5` at least 0.40, `ndcg@10` at least 0.30, `mrr` at least 0.25, `latency_ms` at most 3000                                                                                         |
| `context-pack`         | `core:bench-context`             | `pass_rate`, `source_metadata_coverage` and `facet_order_match_rate` at 1.00, `latency_p95_ms` at most 1000, `leak_count` and `forbidden_term_matches` at 0                                |
| `ai-memory`            | LongMemEval-S and similar suites | `recall@5` at least 0.75, `ndcg@5` 0.70, `recall@10` 0.80, `ndcg@10` 0.70. For each slice with 10 or more cases: `recall@5` at least 0.70, `ndcg@5` 0.55, `recall@10` 0.80, `ndcg@10` 0.60 |
| `longmemeval-v2`       | A combined V2 receipt            | `lafs_gain` and `overall_full_set` at least 0, `memory_query_avg_seconds` at most 200                                                                                                      |

Useful options:

- `--require-metadata store=surreal` and `--require-runtime key=value` prove which stack made the
  report.
- `--min-metric` and `--max-metric` tighten a threshold for one run.
- `--require-accounting` requires the cost block. New citable reports need it.
- `--baseline <report.json>` also fails on any regression against a saved report. Allow known noise
  by name, with `--max-regression <metric>=<amount>`. Choose the metrics with `--baseline-metric`. A
  metric of your own needs a known direction, or a suffix that means lower is better, such as `_ms`,
  `_seconds`, `_count`, `_chars` or `_tokens`.

With no report, `moon run bench-gate` checks the whole ledger: every citable artifact in it, and
every baseline comparison.

### What the Context-Pack Gate Also Requires

- `metadata.retrieval_mode` is `native`, and `metadata.repeat_count` is 20 in CI. The latency limit
  is the p95 over all repeats on the standard CI runner. Change it only with a saved report that
  shows the new number holds.
- The report names its embedding provider, model, dimensions and cache namespace, its tokenizer
  method, dataset, corpus hash, auth manifest, commit and runtime mode. `core:bench-context` fills
  these in.
- `leak_count` counts leaked memories per case. A forbidden item and a forbidden term can be the
  same leak, so the summary uses the larger of the two counts for each case.

### Cost and Latency

The accounting block uses schema `sibyl-eval-accounting-v1`. It records p50 and p95 latency, token
estimates, what the full context would have cost, embedding calls, and the embedding, reader and
judge costs, with the total in `estimated_total_usd`. The cost-latency gate is warning-only until
the ledger has two citable baselines for the same lane. A warning-only gate still requires the
evidence.

## Gates for Features

A release claim about a feature has its own gate and receipt:

| Gate                                                       | What it proves                                                                                                                                                                  |
| ---------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Write-path integrity (`write-path-integrity-receipt.json`) | Sibyl's automatic processes store no invented, circular or worthless memories: `hallucinated_fact_count`, `self_referential_write_count` and `low_signal_write_count` are all 0 |
| Forgetting (`forgetting-receipt.json`)                     | Memories that agents use resist being forgotten                                                                                                                                 |
| `moon run synthesis-gate`                                  | Written documents name a source for every section, never use a memory the reader cannot see, and report their gaps                                                              |
| `moon run adapter-ingest-gate`                             | Imports can resume, remove duplicates correctly, keep private scope, and keep the original source                                                                               |

The two receipts are in `benchmarks/results/ai-memory/`, and `moon run bench-gate` requires them.
The manifest's `gate_contracts` list has every gate and whether it is blocking, warning-only or
planned.

In the forgetting gate, what happened to a memory decides how strongly it resists:

- A citation (`last_used_at`) is the strongest signal, and resets the memory's age.
- Being shown to an agent (`last_recalled_at`) only slows its aging.
- The older `last_accessed_at` field still counts, but a citation takes precedence.

Public claims must keep cited, exposed-only and untouched memories separate. Citation usage is
self-reported by the agent or client. It means "this memory informed an answer", and does not
measure whether the memory improved the outcome.

## Rules for Citing a Result

1. **Cite only what the ledger marks citable.** If a suite is missing from it, add it there first.
2. **Lead with live results.** `bench-live` describes the running system. `bench-live-smoke` is a
   health check, `bench-retrieval` is a test, and an offline baseline is a direction. None of those
   three says anything about production quality or speed.
3. **Keep the report** whenever you cite a number in the docs or a pull request.
4. **Say so when the live stack was unavailable.** Do not put an offline result in its place.
5. **Keep kinds of evidence apart.** Retrieval recall, answer accuracy, LongMemEval-V2 results, cost
   and latency, local-embedding runs and self-reported citations each need their own receipt.
   Without one, label the statement as planned, warning-only, approval-bound or deferred. The doc
   claim gate checks this, and writes `doc-claim-receipt.json`.

### What a Citable Record Contains

Any result in the public docs from LongMemEval, LOCOMO, RULER, or a comparison with another memory
product such as Mem0, Zep or LangMem needs a full record. A headline score is not enough. Gate it
before it enters the ledger:

```bash
moon run bench-gate -- benchmarks/results/ai-memory/<artifact>.json --profile ai-memory
```

The record must have:

- the suite, its version or commit, the dataset, split and preprocessing
- the Sibyl commit, runtime mode, graph engine, store, auth scope, and the corpus or import manifest
- the embedding model, dimensions, index settings, any generation model, tokenizer and context
  budget
- the exact command, timeouts, and environment variables that change behavior
- overall metrics, the complete per-slice table, and per-case results with answer IDs and ranked IDs
- ingestion time, p50 and p95 latency, token and cost estimates, embedding calls, and counts of
  timeouts, errors and skipped cases
- for another product: its version, hosted or self-hosted, how data was ingested, and any tuning
- the claim boundary: what the result supports, and what stays unproven

If an artifact is too large for git, commit a small manifest in its place, with the archive
location, digest, expiry, verification receipt, gate receipt and the exact summary fields.
[`tools/bench`](https://github.com/hyperb1iss/sibyl/blob/main/tools/bench/README.md) has the tool
that builds such an archive. Files in the ledger's `history` directory never change, because nightly
and weekly runs compare against them.

## Compare Two Reports

```bash
moon run bench-compare-reports -- <baseline.json> <candidate.json>
```

The table shows quality, p50 and p95 latency, token estimates, embedding calls and estimated cost
for both.

To compare two deployments, or to check a restore, first give both the same data. Export an archive
on the first server, and preview and import it on the second:

```bash
sibyld migrate export --org-id <org> --output /tmp/migration.tar.gz

sibyld migrate check /tmp/migration.tar.gz
sibyld migrate import /tmp/migration.tar.gz \
  --source-type surreal-archive --target-mode surreal --dry-run
```

Run the import again without `--dry-run`. [Back Up and Restore](../admin/backup-restore.md) explains
what an import replaces. Then run
`moon run bench-live -- --label <deployment> --metadata deployment=<deployment>` against each
server, and compare the reports.

`moon run chaos-archive -- /tmp/migration.tar.gz` checks that damaged copies of the archive, with
wrong checksums, graph counts or organization IDs, are rejected.
