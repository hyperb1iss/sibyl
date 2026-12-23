# Benchmark Tools

This directory has the tools that keep, check and gate benchmark results. Use this page to save an
experiment before its CI artifacts expire, to move it to another machine, or to choose what a reader
model sees in a question-answering run. To run a benchmark, start with
[Benchmark Methodology](../../docs/testing/benchmark-methodology.md).

| File                                | Command                                                                                                          |
| ----------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `eval_gate.py`                      | `moon run bench-gate` checks a saved report against its thresholds                                               |
| `evidence_bundle.py`                | `moon run bench-evidence` saves and restores an experiment, see below                                            |
| `longmemeval_v2_pack_compare.py`    | `moon run longmemeval-v2-pack-compare` compares two sets of LongMemEval-V2 context                               |
| `longmemeval_v2_artifact_bridge.py` | `moon run longmemeval-v2-artifact-bridge` turns official LongMemEval-V2 artifacts into signed inputs for the rig |
| `longmemeval_v2_rig.py`             | `moon run longmemeval-v2-rig` writes the decision receipts of the LongMemEval-V2 release experiment              |

## Save and Move an Experiment

`moon run bench-evidence` puts the files you choose in one local archive, named by its SHA-256
digest. The same files always give the same archive. The command uploads nothing, and does not say
whether the experiment is complete.

Choose everything needed to reconstruct the result: the exact dataset, the per-question report,
configuration, lockfile, source revision, and any prompts or cost receipts stored separately. If the
result depends on memory that Sibyl derived during the run, include the frozen copy of that memory.
A missing input cannot be recovered from a summary.

```bash
moon run bench-evidence -- preserve \
  --store /path/to/private/evidence \
  --file inputs/corpus.json=/path/to/corpus.json \
  --file results/report.json=/path/to/report.json \
  --file source/uv.lock=/path/to/pinned/uv.lock \
  --file source/identity.json=/path/to/source-identity.json
```

The command prints JSON with the bundle path and digest. Copy the bundle over a private channel and
keep the digest somewhere else. Verify and restore it on the receiving machine:

```bash
moon run bench-evidence -- verify \
  --bundle /path/to/bundle.tar.gz --sha256 <recorded-digest>

moon run bench-evidence -- restore \
  --bundle /path/to/bundle.tar.gz --sha256 <recorded-digest> \
  --destination /path/to/new/experiment-inputs
```

Restore requires a destination that does not exist, inside an existing trusted parent directory. It
checks the digest and every file in the archive before it creates that directory. If a write fails,
it removes only the directory it created, so you can retry. Do not read the restored directory until
the command succeeds.

The archive has these limits:

- The tool holds all the selected files in memory, and an archive can be at most 2 GiB. It is not a
  way to back up a database.
- Each name before the `=` can be at most 100 UTF-8 bytes. Use short names.
- Files are stored exactly as supplied. Leave out credentials, and redact private material before
  you bundle it. Keep unredacted evidence in a store with restricted access.
- The bundle is one local file. It does not replace an independent backup.

## Rerun an Experiment on Another Machine

Restore the bundle there and pass the files to the benchmark runner. The live LongMemEval runner
needs a Sibyl API and SurrealDB that you can throw away afterwards; it does not set up a host. Match
the original experiment's API, embedding, worker, and extraction settings. The runner creates its
own organization through local signup, so signup must be open on that server. Keep provider
credentials in the remote environment, never in the archive.

Inspect the runner's current flags before launching:

```bash
moon run bench-longmemeval-live -- --help
```

First verify the restored dataset digest and run the deterministic fixture checks. Then confirm that
the server can ingest and search the data before you pay for a run with reader and judge models. A
conversational LongMemEval result and an official LongMemEval-V2 result use different readers,
judges, datasets, latency rules and cost accounting, so keep their receipts apart. See
[LongMemEval](../../docs/testing/longmemeval.md) and
[LongMemEval-V2](../../docs/testing/longmemeval-v2.md).

## Choose What the Reader Sees

In a question-answering (QA) run, a reader model answers each question from the text Sibyl
retrieved. `--qa-context-arm` chooses how that text is prepared. Set it explicitly when you compare
arms: the command line defaults to `historical-prefix-v1`, and the CI workflow defaults to
`query-passages-v1`. CI also needs a reviewed baseline for the same settings, or an explicit
bootstrap run, which produces candidate evidence that supports no public claim.

| Arm                    | Reader context                                                              |
| ---------------------- | --------------------------------------------------------------------------- |
| `historical-prefix-v1` | Original per-session character prefixes and prompt                          |
| `dated-prefix-v1`      | Complete source spans in retrieval order, with dates and speakers           |
| `query-passages-v1`    | Complete source spans ranked by query-term overlap, with dates and speakers |
| `full-sessions-v1`     | Every selected session in full; overflow fails                              |
| `native-context-v1`    | Actual compiled API Markdown, unchanged; overflow fails                     |

Every arm except `historical-prefix-v1` is limited by `--qa-max-context-tokens` (default 6000),
counted with the `o200k_base` tokenizer. The count covers the context text and leaves out the
wrapping each provider adds. `historical-prefix-v1` keeps its original character limits. The runner
loads the tokenizer before any API or provider call, so a missing tokenizer file fails before
ingestion begins.

`native-context-v1` works only in model mode, because the dataset fixtures cannot score a compiled
context. The run still records search diagnostics, but the reader sees only the Markdown from
`/context/pack`, and the gate checks that Markdown against the receipt the API returned with it. A
native QA score and a search recall score therefore measure different things.
