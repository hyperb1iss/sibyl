---
title: Benchmarks
description: What Sibyl measures, which results you can cite, and how to check a published number
---

# Benchmarks

These pages answer two questions: how well does Sibyl find the right memory, and which numbers about
that can you trust? They are for people who are choosing a memory system, and for people who run the
benchmarks.

::: info No citable number today

Sibyl does not publish a benchmark score today. An earlier LongMemEval-S result predates 1.0 and has
been withdrawn as a public claim. A new number is published only when a full run on a current
release passes the benchmark gate, and
[`manifest.json`](https://github.com/hyperb1iss/sibyl/blob/main/benchmarks/results/ai-memory/manifest.json),
the list of citable results, marks it citable.

:::

## Which Page to Read

- [AI Memory Landscape](./ai-memory-landscape.md) compares Sibyl with other memory systems. It
  explains why most published scores cannot be compared, and says where Sibyl trails.
- [LongMemEval-S](./longmemeval.md) is the main benchmark: 500 questions about past conversations,
  asked through the live API. Read how it runs and what a result may claim.
- [LongMemEval-V2](./longmemeval-v2.md) is a newer benchmark on the work of web agents, run inside
  its official harness.
- [Benchmark Methodology](./benchmark-methodology.md) is for people who run evals: every command,
  the pass thresholds, and the rules for citing a result.

## Why You Can Check a Number

Every full LongMemEval-S run uploads two artifacts:

- **The report**, `longmemeval_live_full.json`. It has the overall, per-type and per-question
  results, with ranked result IDs, latencies, ingest statistics, and the number of results that
  leaked in from another question. It also records the commit, the dataset hash, the embedding
  provider, and the search index settings.
- **The diagnostics**: the server, worker and database logs, and resource statistics.

To check a published number, download the artifact of its run and compare the value with the cited
one. [LongMemEval-S](./longmemeval.md#reproducibility) has the commands.
