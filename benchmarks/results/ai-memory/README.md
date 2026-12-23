# AI Memory Benchmark Results

This directory holds the results that Sibyl may cite in public, and the receipts that release gates
check. `manifest.json` is the ledger: a result can be cited only when it is listed there under
`citable`. [Benchmark Methodology](../../../docs/testing/benchmark-methodology.md) has the rules and
the commands.

| File                                                                                               | What it is                                                                                                                                                                |
| -------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `manifest.json`                                                                                    | The ledger                                                                                                                                                                |
| `longmemeval_sibyl_{raw,hybrid}_20260513.json`, `longmemeval_sibyl_{raw,hybrid}_rc1_20260610.json` | Offline LongMemEval-S runs. They are citable as offline baselines only, not as live results                                                                               |
| `*-receipt.json`                                                                                   | Outcomes of the feature gates, such as forgetting and write-path integrity                                                                                                |
| `history/`                                                                                         | [Summaries of past runs](history/README.md) for regression checks                                                                                                         |
| `external/longmemeval_sibyl_live_full_26304777971.json`                                            | The withdrawn live run from before 1.0. It stays as the source of a `history/` summary. No public page or release note may cite it                                        |
| `external/longmemeval_sibyl_qa_33300782053.json`                                                   | Every question of the September 2026 question-answering run, with 131 of 500 correct. The adapter cut long sessions short, so it is kept for diagnosis and is not citable |

In the ledger, `citable` entries must pass the `ai-memory` gate. `no_regression` entries compare a
result with a named baseline, and fail when a tracked metric drops. `planned` entries are suites
without a result, and are no evidence for anything.

## Add a Result

1. Save the full record, not only the headline. It needs overall and per-slice metrics, every case,
   the dataset, command, commit, runtime mode and caveats. The runtime metadata must name the
   retrieval mode, embedding provider, model and dimensions, tokenizer method, repeat count, auth
   manifest ID and corpus hash.
2. If the file is too large for git, commit an archive manifest in its place. It needs the digest,
   size, how to get the archive, its expiry, the verification and gate receipts, and the exact
   summary fields.
3. Gate it:

   ```bash
   moon run bench-gate -- benchmarks/results/ai-memory/<artifact>.json --profile ai-memory
   ```

4. Add it to `manifest.json`, and run `moon run bench-gate` without arguments. That checks the whole
   ledger.
