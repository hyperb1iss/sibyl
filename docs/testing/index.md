---
title: Benchmarks
description:
  How Sibyl evaluates retrieval quality, what we currently measure, and where we stand against the
  AI memory systems field
---

# Benchmarks

The pages in this section record what we measure, how we measure it, which results may be cited, and
how Sibyl compares with other AI memory systems.

## At A Glance

::: info No citable LongMemEval-S number right now

LongMemEval-S is a public benchmark that tests whether a memory system can find the right past
conversation for a question. An earlier Sibyl result predates 1.0 and has been withdrawn as a public
claim. The benchmark still runs against the live API, with SurrealDB graph and vector retrieval and
OpenAI embeddings. It uses no LLM to extract or rerank memories, and each question gets its own
isolated organization. A new number is published only when a current run passes the benchmark gate
and `benchmarks/results/ai-memory/manifest.json`, the list of citable results, marks it citable.

:::

## Pages In This Section

- [LongMemEval-S](./longmemeval.md): how the live eval runs, what its metrics mean, reproduction
  commands, and what a result may claim.
- [LongMemEval-V2](./longmemeval-v2.md): how Sibyl runs the official test harness for this newer
  benchmark of web-agent memory, and what must be true before a score is published.
- [AI Memory Landscape](./ai-memory-landscape.md): how Sibyl compares with other memory systems, why
  retrieval scores and question-answering scores cannot be compared, and where Sibyl trails current
  research.
- [Benchmark Methodology](./benchmark-methodology.md): every eval command, the pass thresholds, the
  reporting rules, and the format of the citable-results list.

## What We Measure

Each evaluation has a specific scope:

| Eval                          | What it measures                                                                                | When to use it               |
| ----------------------------- | ----------------------------------------------------------------------------------------------- | ---------------------------- |
| `moon run bench-live-smoke`   | Response shape and filtered search on a running server; latency budgets only on request         | Local sanity check           |
| `moon run core:bench-context` | Quality of the context Sibyl assembles for an agent, on eight fixed scenarios (needs `--cases`) | Retrieval and policy changes |
| `moon run bench-live`         | Search quality and latency against the running API                                              | Runtime evidence             |
| `LongMemEval Live Smoke` (CI) | A 25-question sample, on the daily schedule and every manual dispatch                           | Quick regression signal      |
| `LongMemEval Live Full` (CI)  | All 500 questions against a temporary stack, on the Sunday schedule or on request               | Public claims                |
| LongMemEval offline           | The same data replayed through a Chroma index, without the Sibyl API                            | Algorithm baseline           |

Only a full LongMemEval live run that the manifest marks citable can back a public claim about live
retrieval. The other evaluations are checks or baselines.
[Benchmark Methodology](./benchmark-methodology.md) has the exact commands, reporting rules, and
thresholds.

## Why The Numbers Are Reproducible

Every full LongMemEval run uploads two artifacts:

- **The report**, `longmemeval_live_full.json`: overall, per-type, and per-question results with
  ranked result IDs, answer ranks, latencies, ingest statistics, readiness probes, and the number of
  results that leaked in from another question. It also records the commit SHA, dataset hash,
  embedding provider, HNSW (vector index) settings, how result lists were merged, which text was
  indexed, projection and extraction settings, and repeat count.
- **Diagnostics**: the raw server and worker logs, the SurrealDB container log, its inspection
  output and resource statistics, and a copy of the report.

To verify a published number, download the run's artifact, read it with `jq`, and compare it to the
cited value. The [LongMemEval-S page](./longmemeval.md#reproducibility) has the exact commands.
