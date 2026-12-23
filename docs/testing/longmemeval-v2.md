---
title: LongMemEval-V2
description:
  What LongMemEval-V2 measures, how Sibyl runs the official harness, and what a score needs
---

# LongMemEval-V2

Read this page to learn what LongMemEval-V2 measures, whether Sibyl has a score, and how to run the
benchmark yourself. The commands that call no paid model come first.

::: warning No published V2 score

Sibyl has no published V2 score, so do not cite one. The release experiment is blocked at its first
stage: no run that stores the test data has completed both domains. The committed
[receipt](https://github.com/hyperb1iss/sibyl/blob/main/benchmarks/results/longmemeval-v2-release/sibyl-v1-3-aa-rig-blocked-receipt.json)
records the status `RIG_BLOCKED`, which allows neither further paid stages nor a claim about a
score.

:::

## What It Measures

[LongMemEval-S](./longmemeval.md) asks whether a memory system can find the right past conversation.
LongMemEval-V2 tests a complete pipeline on the work of web agents:

1. The memory system stores **trajectories**, which are step-by-step records of an agent using a
   website.
2. For each question, it returns a compact context.
3. A fixed reader model answers from that context, and the official scorers grade the answer.

The questions come in two **domains**, `web` and `enterprise`, and two sizes, or **tiers**, `small`
and `medium`. The Small corpus has 451 questions: 240 web and 211 enterprise.

## How Sibyl Takes Part

The official harness talks to a memory system through a `Memory` interface. Sibyl's adapter,
`benchmarks/longmemeval_v2_memory/sibyl_memory.py`, registers under the name `sibyl_live_api`. For
each memory instance it:

1. Signs in once, reuses the token inside the process, and refreshes it when it expires.
2. Creates a separate Sibyl project, unless you pass `--project-id`.
3. Writes each trajectory with `POST /api/memory/experience`. The server splits it into linked
   records.
4. Waits for the background embedding jobs to finish.
5. Requests context from that project only, with `POST /api/context/pack`.
6. Returns text to the official reader.

The adapter never receives the correct answer, or the IDs of the trajectories that contain it.

Know these limits before you plan a run:

- The adapter returns text only. It can keep references to screenshots in the text, but it does not
  return images.
- A `medium` question can have close to 500 trajectories, which puts heavy load on ingestion and
  search.
- The official harness loads the trajectories into memory, so give it a machine sized for the
  dataset.

## What a Score Needs

There is no published V2 score until both domains complete with the official reader and evaluator. A
result counts only when all of these hold:

- It ran from a checkout of the official LongMemEval-V2 repository, passed as `--official-repo`.
- It used the full dataset: `questions.jsonl`, `haystacks/lme_v2_<tier>.json`, `trajectories.jsonl`,
  and the screenshots if image evidence is on.
- It ran against a live, disposable SurrealDB 4.0.1 and Valkey, with the Sibyl API and worker
  started by `api:serve-local-embeddings` and `api:worker-local-embeddings`. The adapter creates
  projects and memories in that database.
- The reader is normally `qwen/qwen3.5-9b` through OpenRouter, and the judge for the categories that
  a model grades is normally `gpt-5.2`.
- `web` and `enterprise` used the same method and the same tier.
- The combined receipt passes every required check. It records the commit of the official
  repository, both source runs, the dataset hashes, the reader and evaluator models, the LAFS gain
  (the benchmark's official leaderboard metric), latency, and token and cost accounting.

On pull requests and pushes, CI only checks the dataset's metadata. The paid run is a manual
dispatch of the `LongMemEval V2` workflow with `run_official_full: true`. It needs a reachable
reader endpoint, `OPENROUTER_API_KEY` and `OPENAI_API_KEY`.

## Try It Without Paying for Models

Run these from the root of a
[development checkout](https://github.com/hyperb1iss/sibyl/blob/main/CONTRIBUTING.md).

Download the text part of the dataset. Add `--include-trajectory-screenshots` only to test a memory
backend that returns images:

```bash
moon run bench-longmemeval-v2-download -- \
  --data-root .moon/cache/benchmarks/longmemeval-v2-full
```

Check the files. This calls no model and needs no Sibyl server:

```bash
moon run bench-longmemeval-v2-probe -- \
  .moon/cache/benchmarks/longmemeval-v2-full \
  --tier small \
  --validate-trajectories
```

Plan an official run, also without model calls:

```bash
moon run bench-longmemeval-v2-official -- \
  --data-root .moon/cache/benchmarks/longmemeval-v2-full \
  --domain enterprise \
  --tier small \
  --output-dir runs/sibyl_enterprise_small \
  --plan-only \
  --allow-localhost
```

Store the data of one question in a running Sibyl server, without calling the reader or the judge.
The server still computes embeddings with the provider it is set up to use:

```bash
moon run bench-longmemeval-v2-official-full -- \
  --official-repo /path/to/LongMemEval-V2 \
  --data-root .moon/cache/benchmarks/longmemeval-v2-full \
  --domain enterprise \
  --tier small \
  --output-dir runs/sibyl_enterprise_ingest_1 \
  --limit 1 \
  --allow-localhost \
  --save-memory \
  --skip-evaluation
```

## Run Both Domains and Combine Them

Run each domain with the official reader and evaluator. This calls paid models. Run the command once
with `--domain enterprise` and once with `--domain web`, each with its own output directory:

```bash
moon run bench-longmemeval-v2-official-full -- \
  --official-repo /path/to/LongMemEval-V2 \
  --data-root /path/to/longmemeval-v2 \
  --domain enterprise \
  --tier small \
  --output-dir runs/sibyl_enterprise_small \
  --api-url http://127.0.0.1:3334/api \
  --allow-localhost \
  --reader-base-url https://openrouter.ai/api/v1 \
  --reader-model qwen/qwen3.5-9b \
  --reader-api-key-env OPENROUTER_API_KEY \
  --evaluator-model gpt-5.2
```

Then build the submission package with the official scripts:

```bash
python /path/to/LongMemEval-V2/leaderboard/build_submission_step_1_single_operating_point.py \
  runs/sibyl_web_small \
  runs/sibyl_enterprise_small \
  sibyl_live_api \
  official \
  small \
  --method sibyl_live_api \
  --output-root runs/submissions \
  --force

python /path/to/LongMemEval-V2/leaderboard/build_submission_step_2_build_package.py \
  sibyl_live_api \
  runs/SYSTEM_DESCRIPTION.md \
  benchmarks/longmemeval_v2_memory/sibyl_memory.py \
  runs/submissions/sibyl_live_api/operating_points/official \
  --output-root runs/submissions \
  --force

python /path/to/LongMemEval-V2/leaderboard/combine_aggregated_metrics.py \
  runs/sibyl_web_small/aggregated_metrics.json \
  runs/sibyl_enterprise_small/aggregated_metrics.json \
  -o runs/sibyl_small_combined_metrics.json
```

Build the receipt from that package, and gate it. The last command exits with an error when a
required check fails:

```bash
moon run bench-longmemeval-v2-official -- \
  --official-repo /path/to/LongMemEval-V2 \
  --data-root /path/to/longmemeval-v2 \
  --domain combined \
  --tier small \
  --output-dir runs/sibyl_small_combined_receipt \
  --receipt-only \
  --metric-overview runs/submissions/sibyl_live_api/operating_points/official/metric_overview.json \
  --combined-metrics runs/sibyl_small_combined_metrics.json \
  --submission-overview runs/submissions/sibyl_live_api/submission_overview.json \
  --submission-archive runs/submissions/sibyl_live_api.tar.gz \
  --web-output-dir runs/sibyl_web_small \
  --enterprise-output-dir runs/sibyl_enterprise_small \
  --receipt-output runs/sibyl_small_combined_receipt.json

moon run bench-gate -- \
  runs/sibyl_small_combined_receipt.json \
  --profile longmemeval-v2
```

## Compare Retrieval Settings First

This experiment (the code calls it phase 0) shows whether a retrieval change is worth a paid reader
run. It stores the trajectories in three forms, compares five retrieval arms on 32 fixed questions,
and allows reader runs only when the comparison returns `GO`. An **arm** is one configuration that
is run and measured.

Check that the official loader works, then write the plan. Neither command calls a model or changes
a service. Set `--api-url` to the isolated Sibyl server you use for benchmarks. Port 3434 is this
tool's default, and a Sibyl server listens on 3334 unless you set `SIBYL_SERVER_PORT`:

```bash
moon run bench-longmemeval-v2-ablations -- doctor \
  --official-repo .moon/cache/longmemeval-v2-official

moon run bench-longmemeval-v2-ablations -- plan \
  --official-repo .moon/cache/longmemeval-v2-official \
  --data-root .moon/cache/benchmarks/longmemeval-v2-full \
  --output-root .moon/cache/evals/lme-v2-phase0/runs \
  --output .moon/cache/evals/lme-v2-phase0/ablation_plan.json \
  --api-url http://127.0.0.1:3434/api \
  --allow-localhost
```

The plan holds the exact commands to run, in this order:

1. Build the `trajectory_18k`, `state_18k` and `state_8k` memories for both domains.
2. Run the five retrieval arms over the 32 questions.
3. Write one diagnostic report for each arm.

Every step can resume. A memory build saves a checkpoint after each trajectory, and a retrieval run
saves each finished question. Run the same command again to continue. The checkpoint does not
contain the database, so a build cannot resume against a new or deleted one. Saved memory never
contains API tokens, email addresses or passwords. `memory_manifest.json` and
`retrieval_summary.json` record the embedding cost.

When all five reports exist, compare them:

```bash
runs=.moon/cache/evals/lme-v2-phase0/runs/diagnostics
moon run bench-longmemeval-v2-ablations -- gate \
  --slice benchmarks/longmemeval_v2_diagnostic_slice.json \
  --arm trajectory_18k=$runs/trajectory_18k/diagnostic_report.json \
  --arm state_18k=$runs/state_18k/diagnostic_report.json \
  --arm state_8k=$runs/state_8k/diagnostic_report.json \
  --arm state_8k_diverse=$runs/state_8k_diverse/diagnostic_report.json \
  --arm state_8k_diverse_neighbors=$runs/state_8k_diverse_neighbors/diagnostic_report.json \
  --output .moon/cache/evals/lme-v2-phase0/ablation_gate.json
```

| Decision        | When, against the `trajectory_18k` baseline, in the top 10 results                                                              |
| --------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `GO`            | An arm gains at least 15 percentage points in exact context recall, and at least 10 in coverage of evidence from several states |
| `NO-GO`         | Every arm gains less than 8 points in exact context recall                                                                      |
| `RESEARCH-MORE` | Anything else                                                                                                                   |

### Confirm a Winner With the Reader

These steps call paid models. After a `GO`, run the two baseline reader commands from the plan. Then
plan three reader configurations: the baseline, the winner, and the winner limited to the median
number of context tokens the baseline used. `reader-plan` rejects every decision except `GO`:

```bash
moon run bench-longmemeval-v2-ablations -- reader-plan \
  --plan .moon/cache/evals/lme-v2-phase0/ablation_plan.json \
  --gate .moon/cache/evals/lme-v2-phase0/ablation_gate.json \
  --baseline-run web=.moon/cache/evals/lme-v2-phase0/runs/reader/baseline_fixed_reader/web \
  --baseline-run enterprise=.moon/cache/evals/lme-v2-phase0/runs/reader/baseline_fixed_reader/enterprise \
  --output .moon/cache/evals/lme-v2-phase1/reader_plan.json
```

One reader pass is noisy, so repeat the comparison over five. Pass one reuses the finished runs. The
others load the saved memory and ask the questions in a different fixed order. Every pass runs,
whatever the scores so far:

```bash
moon run bench-longmemeval-v2-ablations -- reader-replication-plan \
  --reader-plan .moon/cache/evals/lme-v2-phase1/reader_plan.json \
  --source-run baseline_fixed_reader=.moon/cache/evals/lme-v2-phase0/runs/reader/baseline_fixed_reader \
  --source-run winner_fixed_reader=.moon/cache/evals/lme-v2-phase0/runs/reader/winner_fixed_reader \
  --output-root .moon/cache/evals/lme-v2-phase2/reader_replication \
  --output .moon/cache/evals/lme-v2-phase2/reader_replication_plan.json

OPENROUTER_API_KEY="$(tr -d '\r\n' < openrouter.key)" \
  moon run bench-longmemeval-v2-ablations -- reader-replication-run \
  --plan .moon/cache/evals/lme-v2-phase2/reader_replication_plan.json \
  --max-workers 4

moon run bench-longmemeval-v2-ablations -- reader-replication-report \
  --plan .moon/cache/evals/lme-v2-phase2/reader_replication_plan.json \
  --output .moon/cache/evals/lme-v2-phase2/reader_replication_report.json
```

If the run stops, start it again with the same command. It checks finished passes and continues from
the first one that is missing or invalid. The report gives the accuracy of each pass and of the
majority vote, how stable the answers were, a confidence interval, the difference per domain, the
cost, and a final `GO`, `NO-GO` or `RESEARCH-MORE`.

## The Release Experiment

This is the experiment that would support a public claim. It compares two Sibyl configurations,
named `machine` and `naive`, and then an optional change to how context is rendered. It runs in
stages, and each stage must authorize the next one. It is blocked at the first.

| Stage         | What runs                                                                  | What it must produce before the next stage                        |
| ------------- | -------------------------------------------------------------------------- | ----------------------------------------------------------------- |
| A/A           | Three paired passes of `machine` against itself                            | An A/A authorization with `PASS` or `NEEDS_TWO_MORE`              |
| A/A extension | Two more paired passes, only when the first receipt asks for them          | The final A/A authorization, or a rig-blocked result              |
| Anchor        | One `machine` arm over both domains                                        | An anchor receipt, plus authorization of the race's decision rule |
| Race          | Three paired passes of `machine` against `naive`, and one sanity pass      | A race decision, plus authorization of the render decision rule   |
| Render        | Three paired passes of the change against a control, or none if not needed | A render decision, or a `NOT_APPLICABLE` receipt                  |

The A/A stage measures noise: any difference between a configuration and itself is chance, so later
stages know how large a real difference must be. A paired pass runs both sides with the same seed. A
decision rule is written down before the scores exist (the receipts call this a preregistration).
Every stage runs all of its passes, because scores never stop a stage early.

A stage is **sealed**: its inputs, seeds, commands and cost limits are hashed before the first paid
call, and the runner rejects anything that differs. No command starts the next stage for you.

### Run the First A/A Stage in CI

You need `OPENROUTER_API_KEY` and `OPENAI_API_KEY` as repository secrets, and approval rights for
the `longmemeval-paid` environment. Dispatch from the exact `main` commit you want to test:

```bash
git fetch origin main
source_sha="$(git rev-parse origin/main)"
gh workflow run longmemeval-v2-release-aa.yml \
  --ref main \
  -f experiment_id=sibyl-v1.3-aa \
  -f source_sha="$source_sha"
```

The workflow rejects any ref except `main`, and a SHA that differs from its checkout. It starts six
paid runs, one for each arm. The first, the builder, stores the trajectories and publishes the
databases. The other five, the consumers, restore them. Approve the builder first, and the consumers
after it has published both databases.

When all six pass, a job publishes one bundle with the evidence. Download and import it, with the ID
of the run you dispatched and the ID of the run that owns the bundle:

```bash
controller_run_id=<dispatch-run-id>
aggregation_run_id=<completion-triggered-run-id>
bundle_root="/absolute/path/to/v1.3-aa-ci-bundle"

gh run download "$aggregation_run_id" \
  --repo hyperb1iss/sibyl \
  --name "longmemeval-v2-release-aa-${source_sha}-${controller_run_id}" \
  --dir "$bundle_root"

moon run bench-longmemeval-v2-release-ci -- \
  import-aa \
  --bundle-root "$bundle_root" \
  --output /absolute/path/to/aa-authorization.json
```

The import checks every size and digest again and writes the authorization file. Keep the bundle
next to it. The stored databases expire after 7 days, and the bundle and controller evidence
after 30.

If a run fails, keep its diagnostics and dispatch again with a new experiment ID. Do not mix arms
from separate dispatches, because the bundle check rejects them.

### Run a Later Stage on Your Machine

A local run does not replace the receipt of the A/A stage in CI. It needs these exact inputs:

- macOS 26 or newer. Finished packages are protected with immutable file flags.
- A clean checkout of Sibyl's `main`, at the same commit as `origin/main`. The planner checks this
  against the live remote, and rejects untracked files, dirty submodules and detached checkouts.
- A clean checkout of the official harness at `2cc8c540bdb87fe6761629b585e727e1c4704520`.
- The Hugging Face dataset at revision `f152293e235517d504809563c833d7190b8c713b`, with these
  hashes:

  | File                          | SHA-256                                                            |
  | ----------------------------- | ------------------------------------------------------------------ |
  | `questions.jsonl`             | `0a3ae5ebea938c24d7800e1e0b0828e08ae1646f939a53853b2b8cdc08e292b7` |
  | `trajectories.jsonl`          | `363cec9a8e87aa8d9101ce4e600aadbf7031d674056ebe4f969e8424abc5f3c6` |
  | `haystacks/lme_v2_small.json` | `9b5301defb23a088a5f06e45ff8d5f35e569d78305a66d492046a9fff9b46593` |

- The packaged adapter, and `benchmarks/longmemeval_v2_release_assets/SYSTEM_DESCRIPTION.md`.
- `OPENROUTER_API_KEY` and `OPENAI_API_KEY` in the shell. Never pass a key, or the path of a key
  file, as an argument. Plans, receipts and logs hold only the names of the variables.

The cost cap is \$4.25 for each domain of a `machine`, `naive` or render-control arm, and \$4.75 for
each domain of a render-treatment arm. A reservation or an actual cost above the cap stops the
stage.

**Start the services.** Use a new directory for the database:

```bash
export SIBYL_RELEASE_ROOT=/absolute/path/to/fresh-v1.3-eval-root
mkdir -p "$SIBYL_RELEASE_ROOT/surreal"

COMPOSE_PROJECT_NAME=sibyl-v13-eval SIBYL_REDIS_PORT=6393 \
  docker compose --env-file /dev/null --profile eval --profile redis \
  up -d surrealdb-eval redis
```

Then start the API and the worker in two more terminals, and keep both running until the stage ends:

```bash
moon run api:serve-local-embeddings
moon run api:worker-local-embeddings
```

Do not use the ordinary API and worker tasks here. These two connect to the services above, on ports
8018 and 6393, and compute embeddings with the local `sentence-transformers/all-MiniLM-L6-v2` model.
The adapter checks which model was used and rejects the run otherwise.

**Plan, run, package and verify the stage.** The runner takes one to four workers. Run
`release-arm-package` once for every `runs[].arm_id` in the plan:

```bash
moon run bench-longmemeval-v2-release -- release-plan \
  --spec /absolute/path/to/aa-initial-spec.json \
  --official-repo /absolute/path/to/LongMemEval-V2 \
  --data-root /absolute/path/to/longmemeval-v2-v1-3 \
  --output-root /absolute/path/to/evidence/aa-initial \
  --output /absolute/path/to/plans/aa-initial/stage.json

moon run bench-longmemeval-v2-release -- release-run \
  --plan /absolute/path/to/plans/aa-initial/stage.json \
  --max-workers 4

moon run bench-longmemeval-v2-release -- release-arm-package \
  --plan /absolute/path/to/plans/aa-initial/stage.json \
  --arm-id aa-1-left \
  --packages-root /absolute/path/to/official-packages/aa-initial

moon run bench-longmemeval-v2-release -- release-package \
  --plan /absolute/path/to/plans/aa-initial/stage.json \
  --packages-root /absolute/path/to/official-packages/aa-initial

moon run bench-longmemeval-v2-release -- release-verify \
  --plan /absolute/path/to/plans/aa-initial/stage.json
```

- **Paths.** The plan file and the output root must be absolute, must not exist yet, and must not
  pass through a symlink. Neither may overlap the other or any input. Give each plan its own new
  directory, because that directory becomes immutable with the plan.
- **Planning is free.** It makes no paid call. When the stage runs, it first runs and checks every
  plan-only command.
- **Templates.** Add `--preregistration-template /absolute/path/to/template.json` to
  `release-package` only for the anchor (the race template) and the race (the render template). A
  person must review the template first, and it must contain no scores.
- **Next stage.** Write its spec only after `release-verify` succeeds and its receipt authorizes the
  stage. The extension and the anchor need the A/A authorization. The race needs the final A/A
  authorization and the one the anchor issues. The render stage needs the one the race issues, and
  may have zero runs only when that authorization says so.
- **Rig blocked.** When the A/A stage cannot complete, `release-rig-blocked-authority` turns the
  blocked receipt and its list of dispatches into a formal `RIG_BLOCKED` result.

### When a Stage Stops

Run the same command again with the same plan and paths. The runner checks finished work and does
not repeat or pay for it again. It never deletes or repairs evidence. It stops with an error when it
finds:

- a changed command, source commit, remote, model, runtime or dataset
- modified saved memory
- an incomplete receipt, or a missing cost
- a file it did not write, a symlink that leaves the output root, or partial output

A stage that ended in `FAIL` can resume only when every domain already paid for has a complete,
valid receipt. A failed domain, partial output or a changed artifact needs a new plan with a new
output root. Keep the failed one for audit.
