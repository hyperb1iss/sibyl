---
title: LongMemEval-V2
description:
  How Sibyl runs the official LongMemEval-V2 harness, and what must be true before a score
---

# LongMemEval-V2

[LongMemEval-S](./longmemeval.md) tests whether a memory system can find the right past
conversation. LongMemEval-V2 tests a complete pipeline on the work of web agents. The memory system
stores trajectories (step-by-step records of an agent using a website) and returns compact context
for a question. A fixed reader model then answers from that context, and the official scorers grade
the answer.

Sibyl plugs into the official harness through its `Memory` interface. The adapter, which is the code
that connects the harness to Sibyl, writes each trajectory with `POST /api/memory/experience` and
asks for context with `POST /api/context/pack`. It never receives the correct answer or the IDs of
the trajectories that contain it.

::: warning No published V2 score

Sibyl has no published V2 score. The release experiment described below is blocked at its first
stage: the workflow was started five times on 25 and 26 August 2026, and no builder run completed
both domains. The committed
[receipt](https://github.com/hyperb1iss/sibyl/blob/main/benchmarks/results/longmemeval-v2-release/sibyl-v1-3-aa-rig-blocked-receipt.json)
records the status `RIG_BLOCKED` and allows neither further paid stages nor a score claim.

:::

This page is for people who run the benchmark. It covers the release experiment first, then the
lower-level commands, the retrieval experiments, and the rules for a valid run.

## v1.3 sealed release experiment

The experiment compares two Sibyl configurations, named `machine` and `naive`, and then an optional
change to how context is rendered. It runs in fixed stages, and each stage must authorize the next
one. A few terms recur:

- An **arm** is one complete benchmark run of one configuration over both domains, `web` and
  `enterprise`.
- An **A/A stage** compares a configuration with itself. The difference it measures is noise, so
  later stages know how large a real difference must be.
- **Sealed** means that the inputs, seeds, commands, and cost limits are fixed and hashed before any
  paid call, and that the runner rejects anything that differs.
- A **receipt** is a JSON file that records what ran and the digests of its outputs.

The first A/A stage runs in GitHub Actions. The `LongMemEval V2 Release A/A` workflow starts six
paid workflow runs, one per arm. The first, called the builder, stores the trajectories and
publishes the resulting databases; the other five, called consumers, restore those databases. When
all six pass, a job triggered by their completion publishes one bundle with the evidence.

You can also run stages locally, for the later stages and for investigation. A local run does not
replace the receipt of the A/A stage that ran in CI.

### Run initial A/A in CI

Set `OPENROUTER_API_KEY` and `OPENAI_API_KEY` as repository secrets. The paid child jobs use the
`longmemeval-paid` environment. Approve the builder first, then approve the five consumers after the
builder publishes the frozen web and enterprise databases.

Dispatch from the exact `main` commit under evaluation:

```bash
git fetch origin main
source_sha="$(git rev-parse origin/main)"
gh workflow run longmemeval-v2-release-aa.yml \
  --ref main \
  -f experiment_id=sibyl-v1.3-aa \
  -f source_sha="$source_sha"
```

The controller rejects any ref other than `main` and any requested SHA that differs from its
checkout. Each child run records its workflow run ID, source SHA, seeds, dataset revision, reader,
evaluator, runtime settings, and the baseline it used. The builder uploads each frozen database
separately from the scored evidence. Consumer jobs check its manifest and digests before they
restore it.

After the bundle is published, download and import it. Replace the two run IDs with the dispatch run
and the completion-triggered run that owns the bundle:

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

The import command checks every file size and digest again. It also checks the six workflow runs,
the builder they used, the source commit, and the experiment against the bundle manifest. It then
writes the authorization file and changes only the local artifact paths. Keep the downloaded bundle
with the generated authorization. Frozen database artifacts expire after seven days. The final A/A
bundle and controller evidence remain available for 30 days.

If a child run fails, keep its diagnostics and rerun the controller with a new experiment ID. Do not
mix successful arms from separate controller runs; the bundle validator rejects them.

### Run a local sealed stage

Do not generate a paid plan from a feature branch. Create a clean checkout of `main`, fetch the
remote, and confirm that local `main` and `origin/main` name the same commit. The planner repeats
those checks against the live remote and rejects untracked files, dirty submodules, moved refs, and
detached checkouts.

### Fixed inputs

The release contract accepts one exact input set:

- The official harness checkout is clean at `2cc8c540bdb87fe6761629b585e727e1c4704520`.
- The Hugging Face dataset revision is `f152293e235517d504809563c833d7190b8c713b`.
- The complete Small corpus has 451 questions: 240 web and 211 enterprise.
- The public package description is
  `benchmarks/longmemeval_v2_release_assets/SYSTEM_DESCRIPTION.md`.
- The packaged adapter is `benchmarks/longmemeval_v2_memory/sibyl_memory.py`.
- The reader is `qwen/qwen3.5-9b` through OpenRouter. The judge is `gpt-5.2`.
- The Sibyl API points at a disposable local stack with a database reserved for this experiment.
- Packages are published on macOS 26 or newer. Completed arm and stage packages are protected with
  immutable filesystem flags.

The planner requires these dataset payload hashes:

| Payload                       | SHA-256                                                            |
| ----------------------------- | ------------------------------------------------------------------ |
| `questions.jsonl`             | `0a3ae5ebea938c24d7800e1e0b0828e08ae1646f939a53853b2b8cdc08e292b7` |
| `trajectories.jsonl`          | `363cec9a8e87aa8d9101ce4e600aadbf7031d674056ebe4f969e8424abc5f3c6` |
| `haystacks/lme_v2_small.json` | `9b5301defb23a088a5f06e45ff8d5f35e569d78305a66d492046a9fff9b46593` |

The stage spec also fixes the local API URL, concurrency, retries, context size limits, retrieval
mode, seeds, arm configuration, the saved memory each arm uses, and the cost cap per domain. Local
paths stay in the private plan. The public record of a run contains only the repository, ref,
commit, run UUID, and attempt number.

### Credentials and approval

Set both provider variables in the parent shell before the paid command:

```bash
: "${OPENROUTER_API_KEY:?set OPENROUTER_API_KEY in the parent shell}"
: "${OPENAI_API_KEY:?set OPENAI_API_KEY in the parent shell}"
```

Do not pass a token value or a credential-file path as a CLI argument. Plans, receipts, and redacted
logs contain environment variable names only. Before any paid call, each domain must complete a
plan-only run over the full Small corpus that reserves its cost. The cap is \$4.25 per domain for
machine, naive, and render-control arms, and \$4.75 per domain for render-treatment arms. A
reservation or an actual cost above the cap stops the stage.

### One stage at a time

Each stage has a separate spec, plan, paid output root, official-arm package root, and final
receipt. No command creates the next stage.

| Stage         | Fixed work                                                                     | Required authority before the next stage                            |
| ------------- | ------------------------------------------------------------------------------ | ------------------------------------------------------------------- |
| A/A initial   | Three paired machine-versus-machine passes                                     | A/A authorization with `PASS` or `NEEDS_TWO_MORE`                   |
| A/A extension | Two additional paired passes, only when the initial receipt requires them      | Final five-pass A/A authorization or a rig-blocked result           |
| Anchor        | One machine arm over both domains                                              | Post-decontamination anchor plus race preregistration authorization |
| Race          | Three machine-versus-naive paired passes and one matched-geometry sanity pass  | Race decision plus render preregistration authorization             |
| Render        | Three control-versus-treatment paired passes, or zero runs when not applicable | Render decision or a canonical `NOT_APPLICABLE` receipt             |

The initial A/A stage always runs all three declared passes. The extension always runs both extra
passes. Race and render always run every declared pass. Scores never stop a pass wave early.

In the table, "machine" and "naive" are the two configurations, a "paired pass" runs both sides of a
comparison with the same seed, and a "preregistration" is a decision rule written down before the
scores exist.

Create the next spec only after the prior stage package authorizes it. The A/A extension and the
anchor each need the A/A authorization. The race needs the final A/A authorization and the race
preregistration authorization that the anchor issues. The render stage needs the render
preregistration authorization that the race issues. A render spec with zero runs is valid only when
that authorization says the treatment is not applicable.

When the A/A stage cannot complete at all, `release-rig-blocked-authority` turns the committed
blocked receipt and its dispatch ledger into a formal `RIG_BLOCKED` result.

### Plan a stage

Prepare an isolated database directory, then start the pinned SurrealDB 4.0.1 eval service and
Valkey:

```bash
export SIBYL_RELEASE_ROOT=/absolute/path/to/fresh-v1.3-eval-root
mkdir -p "$SIBYL_RELEASE_ROOT/surreal"

COMPOSE_PROJECT_NAME=sibyl-v13-eval SIBYL_REDIS_PORT=6393 \
  docker compose --env-file /dev/null --profile eval --profile redis \
  up -d surrealdb-eval redis
```

The eval service listens on port 8018. Its block cache is limited to 8 GiB and its in-memory write
table to 512 MiB, so that storing the full Small corpus does not use all of the machine's memory.

Start the release API and worker in two more terminals:

```bash
moon run api:serve-local-embeddings
moon run api:worker-local-embeddings
```

The release experiment requires both tasks. Each connects to SurrealDB on port 8018 and Valkey on
port 6393, installs `sentence-transformers==6.0.0`, and uses the `local` embedding provider with
`sentence-transformers/all-MiniLM-L6-v2`. Do not substitute the generic API or worker task, and keep
both processes running until the stage ends. The adapter checks that the worker and the API really
used the MiniLM model, and rejects the run otherwise.

Choose paths for the plan file and the paid output root that meet these conditions:

- Both are absolute, do not exist yet, and do not pass through a symlink.
- The plan file sits in its own new directory. That directory is made immutable together with the
  plan, so each later stage needs another one.
- Neither path overlaps the other, the Sibyl checkout, the official checkout, the dataset, the stage
  spec, or the packaged description and adapter.

```bash
moon run bench-longmemeval-v2-release -- release-plan \
  --spec /absolute/path/to/aa-initial-spec.json \
  --official-repo /absolute/path/to/LongMemEval-V2 \
  --data-root /absolute/path/to/longmemeval-v2-v1-3 \
  --output-root /absolute/path/to/evidence/aa-initial \
  --output /absolute/path/to/plans/aa-initial/stage.json
```

Planning makes no paid call and does not create the paid output root. It records the source and
input digests, a separate execution UUID for each arm, and every plan-only and paid command for both
domains.

### Run the sealed stage

The runner accepts one to four workers. Four is the default for this experiment.

```bash
moon run bench-longmemeval-v2-release -- release-run \
  --plan /absolute/path/to/plans/aa-initial/stage.json \
  --max-workers 4
```

Paid runs execute in waves. Before the first wave, the runner executes and checks every plan-only
command. A later wave that reuses saved memory first checks the memory of both domains again. When a
wave ends, the runner validates its output and every official artifact before it records the
results. If one run fails, no later wave starts.

### Package each official arm

Run the arm command once for every `runs[].arm_id` in the sealed plan. All arms of a stage share one
new package root. The command publishes one immutable package per arm, or validates the existing
package when you retry. It does not package the stage result.

```bash
moon run bench-longmemeval-v2-release -- release-arm-package \
  --plan /absolute/path/to/plans/aa-initial/stage.json \
  --arm-id aa-1-left \
  --packages-root /absolute/path/to/official-packages/aa-initial
```

The command runs the official builders for the operating point, submission, combined metrics, and
receipt in a staging directory they cannot write outside of. The package records the redacted logs,
exact commands, return codes, outputs, the public system description, and the adapter.

### Package and verify the stage

A/A and render packaging need no preregistration template. Anchor packaging needs the race template,
and race packaging needs the render template. Both templates must be reviewed and must contain no
scores. The command adds the receipts of the earlier stages itself; a template cannot supply scores,
stack details, or digests.

```bash
moon run bench-longmemeval-v2-release -- release-package \
  --plan /absolute/path/to/plans/aa-initial/stage.json \
  --packages-root /absolute/path/to/official-packages/aa-initial

moon run bench-longmemeval-v2-release -- release-verify \
  --plan /absolute/path/to/plans/aa-initial/stage.json
```

Add `--preregistration-template /absolute/path/to/template.json` only for anchor or race packaging.
The stage package contains the paired-pass artifacts, the stage result with its scores, the stage
receipt, and, when the stage issues one, an authorization for the next stage that contains no
scores. The command makes the finished files immutable before it reports `PACKAGED`.
`release-verify` opens that package, recomputes the result, checks the current inputs and status
again, and prints the stage receipt.

### Restart and failure rules

To retry, run the same command with the same plan and paths. The runner validates an arm or stage
that already completed and does not run it again. It never deletes or silently repairs evidence. It
stops with an error when it finds any of these:

- a changed command, source commit, remote, model, runtime, or dataset
- modified saved memory
- an incomplete receipt or a missing cost
- a file it did not write, a symlink that leaves the output root, or partial output

A stage that ended in `FAIL` can resume only when every domain already paid for has a complete
receipt whose cost, artifacts, and command log still validate. The retry repeats all planning checks
before it reuses those domains, so it does not pay for them twice. A failed domain, partial output,
or a changed artifact needs a new plan with a new output root. Keep the failed root for audit. Do
not start the next stage until `release-verify` succeeds and its receipt authorizes it.

## Lower-level commands

Download the text-context dataset slice:

```bash
moon run bench-longmemeval-v2-download -- \
  --data-root .moon/cache/benchmarks/longmemeval-v2-full
```

Add `--include-trajectory-screenshots` only when testing a memory backend that returns image context
items.

Check the dataset files without model calls or a Sibyl server:

```bash
moon run bench-longmemeval-v2-probe -- \
  /path/to/longmemeval-v2 \
  --tier medium \
  --validate-trajectories
```

Plan an official run without model calls:

```bash
moon run bench-longmemeval-v2-official -- \
  --data-root /path/to/longmemeval-v2 \
  --domain enterprise \
  --tier small \
  --output-dir runs/sibyl_enterprise_small \
  --plan-only \
  --allow-localhost
```

Run one official domain with the official runtime dependencies:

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

Test live Sibyl ingestion without reader or evaluator model calls:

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

## Resumable Phase-0 Ablations

This workflow tests retrieval settings before anyone pays for full reader runs. It stores the
trajectories in three different forms once, compares five retrieval arms on 32 fixed questions, and
allows three reader configurations only after the comparison returns `GO`.

Validate that the official loader and its import-time dependencies are available:

```bash
moon run bench-longmemeval-v2-ablations -- doctor \
  --official-repo .moon/cache/longmemeval-v2-official
```

Write the complete experiment plan without model calls or service changes. Set `--api-url` to the
isolated Sibyl server you use for the benchmark. The example uses port 3434, the default of this
tool; a Sibyl server listens on 3334 unless you set `SIBYL_SERVER_PORT`.

```bash
moon run bench-longmemeval-v2-ablations -- plan \
  --official-repo .moon/cache/longmemeval-v2-official \
  --data-root .moon/cache/benchmarks/longmemeval-v2-full \
  --output-root .moon/cache/evals/lme-v2-phase0/runs \
  --output .moon/cache/evals/lme-v2-phase0/ablation_plan.json \
  --api-url http://127.0.0.1:3434/api \
  --allow-localhost
```

The plan contains executable Moon command arrays for:

1. `trajectory_18k`, `state_18k`, and `state_8k` memory builds for both domains.
2. Five retrieval-only arms over the 32 frozen questions.
3. One diagnostic report per arm.
4. The `GO`, `NO-GO`, and `RESEARCH-MORE` thresholds, which are fixed before any run.

Each memory-build command includes `--save-memory`, `--skip-evaluation`, and a dedicated
`--checkpoint-dir`. After each completed trajectory, the adapter saves the chunks it wrote, the
completed IDs, pending background job IDs, project, run, representation, and provider usage. Running
the same command again with the same isolated API and database resumes after the last saved
trajectory. The checkpoint does not contain the SurrealDB data itself, so it cannot resume against a
fresh or deleted database.

Each completed memory artifact contains:

- `memory_config.json`, without API tokens, email addresses, or passwords.
- `chunk_catalog.jsonl.gz`, which lets retrieval add neighboring chunks without storing the
  trajectories again.
- `memory_manifest.json`, with hashes, ingest provenance, and provider-reported embedding cost.

Retrieval runs save one result per completed question. A restart checks the run and memory hashes,
skips completed questions, and rewrites the final JSONL file in a fixed order. Query embedding cost
and latency are summarized in `retrieval_summary.json`.

After all five diagnostic reports exist, run the comparison:

```bash
moon run bench-longmemeval-v2-ablations -- gate \
  --slice benchmarks/longmemeval_v2_diagnostic_slice.json \
  --arm trajectory_18k=.moon/cache/evals/lme-v2-phase0/runs/diagnostics/trajectory_18k/diagnostic_report.json \
  --arm state_18k=.moon/cache/evals/lme-v2-phase0/runs/diagnostics/state_18k/diagnostic_report.json \
  --arm state_8k=.moon/cache/evals/lme-v2-phase0/runs/diagnostics/state_8k/diagnostic_report.json \
  --arm state_8k_diverse=.moon/cache/evals/lme-v2-phase0/runs/diagnostics/state_8k_diverse/diagnostic_report.json \
  --arm state_8k_diverse_neighbors=.moon/cache/evals/lme-v2-phase0/runs/diagnostics/state_8k_diverse_neighbors/diagnostic_report.json \
  --output .moon/cache/evals/lme-v2-phase0/ablation_gate.json
```

The comparison returns `GO` when any arm beats the `trajectory_18k` baseline by at least 15
percentage points in exact context recall and by at least 10 points in multi-state evidence
coverage, both in the top 10 results. It returns `NO-GO` when every arm gains less than 8 points in
exact context recall, and `RESEARCH-MORE` otherwise.

The experiment plan contains the two baseline reader commands. Run those only after the comparison
returns `GO`. `reader-plan` rejects every decision except `GO`. With a `GO` and completed baseline
reader runs, it plans three configurations: the baseline, the winner, and the winner limited to the
median number of context tokens the baseline used.

```bash
moon run bench-longmemeval-v2-ablations -- reader-plan \
  --plan .moon/cache/evals/lme-v2-phase0/ablation_plan.json \
  --gate .moon/cache/evals/lme-v2-phase0/ablation_gate.json \
  --baseline-run web=.moon/cache/evals/lme-v2-phase0/runs/reader/baseline_fixed_reader/web \
  --baseline-run enterprise=.moon/cache/evals/lme-v2-phase0/runs/reader/baseline_fixed_reader/enterprise \
  --output .moon/cache/evals/lme-v2-phase1/reader_plan.json
```

Repeat the baseline-versus-winner comparison over five reader passes. Pass one reuses the completed
reader runs. Passes two through five use fixed question-order seeds and load the saved memory, so
they do not store trajectories or embed them again. Every pass must run; intermediate scores never
stop the comparison early.

```bash
moon run bench-longmemeval-v2-ablations -- reader-replication-plan \
  --reader-plan .moon/cache/evals/lme-v2-phase1/reader_plan.json \
  --source-run baseline_fixed_reader=.moon/cache/evals/lme-v2-phase0/runs/reader/baseline_fixed_reader \
  --source-run winner_fixed_reader=.moon/cache/evals/lme-v2-phase0/runs/reader/winner_fixed_reader \
  --output-root .moon/cache/evals/lme-v2-phase2/reader_replication \
  --output .moon/cache/evals/lme-v2-phase2/reader_replication_plan.json
```

The runner validates completed receipts before skipping them, executes one pass wave at a time, and
writes a log beside each run. Restarting the same command resumes from the first incomplete or
invalid receipt.

```bash
OPENROUTER_API_KEY="$(tr -d '\r\n' < openrouter.key)" \
  moon run bench-longmemeval-v2-ablations -- reader-replication-run \
  --plan .moon/cache/evals/lme-v2-phase2/reader_replication_plan.json \
  --max-workers 4
```

After all five passes validate, build the replication report. It contains per-pass and majority-vote
accuracy, how stable each answer was, a bootstrap confidence interval over questions, the difference
per domain, provider-reported cost, and the final `GO`, `NO-GO`, or `RESEARCH-MORE` decision.

```bash
moon run bench-longmemeval-v2-ablations -- reader-replication-report \
  --plan .moon/cache/evals/lme-v2-phase2/reader_replication_plan.json \
  --output .moon/cache/evals/lme-v2-phase2/reader_replication_report.json
```

A result that is valid for the leaderboard needs both domains at the same tier and method:

```bash
moon run bench-longmemeval-v2-official-full -- ... --domain enterprise --tier small
moon run bench-longmemeval-v2-official-full -- ... --domain web --tier small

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

Build the receipt from the official submission package:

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
```

Gate the receipt before pinning it as release evidence:

```bash
moon run bench-gate -- \
  runs/sibyl_small_combined_receipt.json \
  --profile longmemeval-v2
```

## Honest-Run Requirements

- Official LongMemEval-V2 checkout available through `--official-repo`.
- Full dataset prepared with `questions.jsonl`, `haystacks/lme_v2_<tier>.json`,
  `trajectories.jsonl`, and screenshots if image evidence is enabled.
- Live disposable SurrealDB 4.0.1 and Valkey services, plus the Sibyl API and worker started with
  `api:serve-local-embeddings` and `api:worker-local-embeddings`. The adapter creates projects and
  memories in that database.
- Reader model endpoint, normally OpenRouter `qwen/qwen3.5-9b` with `OPENROUTER_API_KEY`.
- Evaluator key/model for LLM-graded categories, normally `gpt-5.2`.
- Same method and tier for `web` and `enterprise` before combining metrics.
- Combined receipt with official repo SHA, official harness presence, source web/enterprise run
  artifacts, dataset hashes, reader and evaluator models, the LAFS gain (the benchmark's official
  leaderboard metric), latency, token and cost accounting, and a PASS for every required check.

## Adapter Contract

`benchmarks/longmemeval_v2_memory/sibyl_memory.py` registers `sibyl_live_api` with the official
harness.

For each memory instance it:

1. Signs in once, reuses the token inside the process, and refreshes it when it expires.
2. Creates an isolated Sibyl project unless `--project-id` is supplied.
3. Writes each trajectory with `POST /api/memory/experience`. The server splits it into linked
   records.
4. Waits for the background embedding jobs to finish.
5. Requests context from that project only, with `POST /api/context/pack`.
6. Returns text context items to the official reader.

LongMemEval-S separates questions by giving each one its own organization. V2 separates memory
instances by project, so the run does not need a new signup for each one.

## Claim Boundary

Sibyl can run inside the official harness, and that is all the current V2 work shows. There is no
published V2 score until both domains complete with the official reader and evaluator.

On pull requests and pushes, the CI workflow only checks the dataset metadata. The paid official run
is manual, through `workflow_dispatch` with `run_official_full: true`. It requires a reachable
Qwen3.5-9B reader endpoint, `OPENROUTER_API_KEY`, and `OPENAI_API_KEY`.

Known limits:

- The adapter returns text context only. It keeps screenshot references in the text when requested,
  but it does not return images.
- Medium haystacks can approach 500 trajectories per question, which puts heavy load on ingestion
  and search.
- The official harness loads trajectories into memory. Large runs should use a machine sized for the
  dataset and model endpoints.
