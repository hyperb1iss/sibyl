---
title: LongMemEval-S
description: How Sibyl runs LongMemEval-S on the live API path, and what a result can claim
---

# LongMemEval-S

LongMemEval-S is a public benchmark of 500 questions. Each question comes with a set of past chat
sessions, called its haystack, and one or more of those sessions hold the answer. Sibyl runs the
benchmark as a retrieval test against its live API: store the haystack, search with the question,
and check whether the right sessions come back. No LLM extracts or reranks memories in this run.

This page records how the eval works, what its metrics mean, and what a result is allowed to claim.

## Current Status

::: warning No citable retrieval number

Sibyl does not currently publish a LongMemEval-S retrieval number. The earlier headline run predates
1.0 and has been withdrawn as a public claim. A new number appears here only after a live full run
on a current release passes `moon run bench-gate` and `benchmarks/results/ai-memory/manifest.json`
lists its artifact as citable.

:::

The same rule covers the README, these docs, release notes, and the project site: they cite a
LongMemEval-S number only when the manifest does.

## How The Eval Runs

The GitHub workflow starts a temporary stack (SurrealDB, the API server, and the worker). For each
question, the eval driver then calls the same HTTP API a client would:

1. Signs up a throwaway user and organization, so every haystack lands in its own SurrealDB
   namespace, separate from every other question.
2. Writes the haystack as `session` entities through `POST /api/entities/bulk`, in batches of 128.
   Embeddings are generated during the request.
3. Lets the server's follow-up jobs run in the background. These jobs derive smaller linked records
   from each session without an LLM (Sibyl calls this memory projection). By default the run does
   not wait for them.
4. Polls `/api/search` until the new namespace is ready.
5. Searches `/api/search` with the LongMemEval question.
6. Maps the returned `session` entities back to LongMemEval session IDs by metadata.
7. Scores `hit@k`, strict `recall@k`, and `nDCG@k` against the answer key.

The workflow uploads the per-question results and the stack diagnostics when the run ends.

The full eval always runs with `SIBYL_AUTO_EXTRACT_ENTITIES=false`. LLM extraction is an optional
background feature, so the full benchmark measures retrieval without it. Only the 25-question smoke
job can turn extraction on.

## What The Metrics Mean

- **`hit@k`** means at least one correct answer session appears in the top `k`.
- **Strict `recall@k`** is the multi-answer metric. When a question has several correct sessions, it
  measures the fraction surfaced, not just whether any of them appeared. A two-answer question
  scored 1/2 contributes 0.5 to strict recall but 1.0 to hit.
- **`nDCG@k`** rewards ranking the correct sessions higher inside the top `k`.

Many LongMemEval-S questions have multiple correct sessions, so `hit@k` and strict `recall@k`
measure different things. Any published Sibyl result reports both.

## Claim Boundary

LongMemEval scores are easy to overstate. A LongMemEval-S result from this harness is:

- **Not "100% recall."** A perfect `hit@5` says nothing about strict `recall@5`.
- **Not "zero API."** The retrieval path uses OpenAI's `text-embedding-3-small` (1024 dimensions).
  It uses no LLM extraction or LLM reranking, but it does call the embedding API.
- **Not "we beat everyone."** See [AI Memory Landscape](./ai-memory-landscape.md) for how
  comparisons across the field go wrong.
- **Not "downstream QA accuracy."** This is a retrieval metric (did we surface the right session),
  not an answer-quality metric (did the model answer the question correctly using the surfaced
  sessions). Many published memory benchmarks measure the latter; mixing the two compares unlike
  things.

## Reproducibility

The eval is defined in `.github/workflows/eval.yml`. A manual dispatch accepts these inputs, among
others. The values shown are the defaults, except `run_longmemeval_full`, which you must set to
`true`:

```yaml
longmemeval_concurrency: 1
longmemeval_corpus_text_policy: user-and-assistant-turns-v1
longmemeval_wait_for_memory_extraction: false
longmemeval_wait_for_memory_projection: false
longmemeval_graph_hnsw_efc: 150
longmemeval_graph_hnsw_m: 12
longmemeval_graph_knn_ef: 40
run_longmemeval_full: true
```

To inspect a run from your shell:

```bash
# Inspect run metadata
gh run view <run-id> --repo hyperb1iss/sibyl \
  --json status,conclusion,url,headSha,jobs

# Download the artifacts
mkdir -p /tmp/sibyl-eval-<run-id>
gh run download <run-id> --repo hyperb1iss/sibyl \
  --dir /tmp/sibyl-eval-<run-id>

# Parse the overall + per-type metrics
jq '{completion_status,total_questions,completed_questions,elapsed_seconds,
     overall,per_type,metadata,runtime,dataset,sibyl_commit,repeat_count,k_values}' \
  /tmp/sibyl-eval-<run-id>/longmemeval-live-full-*/longmemeval_live_full.json
```

To rerun the eval from a fork against your own ephemeral stack, fork the repo and dispatch the "Live
Runtime Eval" workflow with `run_longmemeval_full=true`. The job starts its own SurrealDB, API
server, and worker, then removes them at the end. If you run the eval driver yourself, it refuses to
write to localhost unless you pass `--allow-localhost`.

Gate a downloaded artifact before treating it as evidence:

```bash
moon run bench-gate -- /tmp/sibyl-eval-<run-id>/longmemeval-live-full-*/longmemeval_live_full.json \
  --profile ai-memory
```

## QA-Accuracy Lane

LongMemEval-S also has a separate end-to-end QA-accuracy lane. That lane answers a different
question from retrieval recall: after Sibyl retrieves sessions, can a reader model produce a correct
answer, and does the judge mark it correct?

Sibyl has the harness and gate for that lane, but no public QA-accuracy number is citable until a
pinned model-backed artifact lands. A pinned artifact is a committed full run that later runs are
compared against. That run uses:

| Field         | Value                                      |
| ------------- | ------------------------------------------ |
| Reader        | `gpt-4o`                                   |
| Judge         | `gpt-5.2`                                  |
| QA schema     | `sibyl-longmemeval-s-qa-v1`                |
| Reader prompt | `sibyl-longmemeval-reader-v1`              |
| Judge prompt  | `sibyl-longmemeval-judge-v1`               |
| Rubric        | `longmemeval-s-answer-correctness-v1`      |
| Context       | `query-passages-v1`, at most 6,000 tokens  |
| Baseline file | `pinned-longmemeval-s-qa.json` once seeded |

The GitHub workflow enables the paid QA pass only for the Sunday full run or a manual dispatch with
`run_longmemeval_qa=true`. Before it spends anything, the workflow checks that the run can be
compared with the pinned baseline, and it stops with an error when that file is missing. Until the
file exists, the Sunday run stops there too, before any retrieval runs. To produce the first
baseline, dispatch with `bootstrap_longmemeval_qa_baseline=true` as well. The result of a bootstrap
run is a candidate for review, and it is not citable until it is pinned. `longmemeval_qa_limit`,
which limits QA to a sample of questions, works only together with the bootstrap input.

The gate is:

```bash
moon run bench-gate -- .moon/cache/evals/longmemeval_live_full.json \
  --profile ai-memory \
  --require-accounting \
  --require-qa \
  --require-runtime qa_mode=model \
  --require-runtime qa_reader_model=gpt-4o \
  --require-runtime qa_judge_model=gpt-5.2 \
  --require-runtime qa_context_arm=query-passages-v1 \
  --require-runtime qa_context_tokenizer=o200k_base \
  --require-runtime qa_max_context_tokens=6000
```

Once `benchmarks/results/ai-memory/pinned-longmemeval-s-qa.json` exists, the same gate also compares
`qa_accuracy` against that baseline and fails on a regression larger than 1.0 percentage point.

## Replay Quality Gate

A ranking change can be tried against a saved 500-question artifact before you dispatch another full
live run:

```bash
moon run bench-longmemeval-replay -- /path/to/longmemeval_live_full.json --strategy heuristic
```

The other strategies are `identity`, `coverage`, `learned`, and `oracle`. A replay catches
regressions cheaply, but its result is never a public score. Only a full live API run can produce a
citable number.

## Why The Eval Looks Like This

Four choices make these results hard to compare directly with some other published numbers:

1. **Live API path.** The harness signs up, creates an organization, writes entities, and searches
   through the HTTP API. An offline benchmark that skips these steps measures a different system
   from the one users get.
2. **Per-question physical tenant isolation.** Every question lives in its own SurrealDB namespace
   so a search cannot return sessions from another question's haystack. Every artifact records
   `cross_question_result_count`, and the gate requires it to be zero. In a system that separates
   tenants by a metadata filter, one forgotten `WHERE` clause can break the boundary.
3. **No LLM extraction or LLM reranking.** Both are legitimate techniques, and Sibyl supports LLM
   extraction in the background, but the retrieval baseline must not depend on either. A reranker
   can raise scores, and it adds time and cost to every query.
4. **Strict recall, reported alongside hit.** Some published results label `hit@k` as `recall@k`,
   which overstates quality. Sibyl's own first offline runner did the same. Reports carry both
   metrics under their own names.

## Open Items

- LongMemEval-S is 500 questions. LongMemEval-M is not covered, and
  [LongMemEval-V2](./longmemeval-v2.md) has its own harness and claim rules.
- No QA-accuracy score is public until a pinned model-backed artifact is published.
- The full live eval uses OpenAI embeddings. CI also runs a small smoke test with the local
  `all-MiniLM-L6-v2` model, but there is no published full run with local embeddings to compare with
  systems that report local-embedding numbers.

## Related

- [AI Memory Landscape](./ai-memory-landscape.md): how Sibyl compares with other memory systems
- [Retrieval System Architecture](../architecture/retrieval-system.md): how the retrieval path works
- [Benchmark Methodology](./benchmark-methodology.md): the broader eval ladder, gates, and reporting
  rules
