# Usage Rerank Study

Sibyl records which memories agents are shown and which they cite. This study asks whether that
record could improve search ranking. The answer for the data of August 2026 is **no**: read
[`FEASIBILITY.md`](FEASIBILITY.md) for the numbers and the reasons. Use the scripts here to ask the
question again when there is more data. They only measure, and change nothing in Sibyl.

## Run It

```bash
uv run python benchmarks/usage_rerank/extract.py
uv run python benchmarks/usage_rerank/whatif.py
uv run python benchmarks/usage_rerank/whatif.py --interactive-only
```

`extract.py` reads a live database. It is safe to point at a shared development server: it sends
only `SELECT` statements, and checks each one against a list of forbidden operations first. To
summarize again without the database, use the rows from the last run:

```bash
uv run python benchmarks/usage_rerank/extract.py \
  --from-jsonl benchmarks/usage_rerank/out/usage_events.jsonl
```

Set the connection with `SIBYL_P5_SURREAL_HTTP_URL`, `SIBYL_P5_SURREAL_USERNAME`,
`SIBYL_P5_SURREAL_PASSWORD`, `SIBYL_P5_CONTENT_NAMESPACE` and `SIBYL_P5_CONTENT_DATABASE`, and the
output directory with `SIBYL_P5_OUT`. The events are in the shared content namespace
(`sibyl_content`), not in the namespace of an organization.

The committed files in `out/` are the summaries of the run on 2026-08-03. The rows themselves
(`usage_events.jsonl`, `exposure_sessions.jsonl`) stay out of git, and `extract.py` writes them
again in seconds.

The tests use fixtures and need no database:

```bash
uv run pytest tools/tests/test_usage_rerank_harness.py -q
```

## Files

| File         | What it does                                                                                          |
| ------------ | ----------------------------------------------------------------------------------------------------- |
| `extract.py` | Command: reads the database, writes the rows and a summary                                            |
| `whatif.py`  | Command: writes a report of what another ranking would have changed                                   |
| `events.py`  | Reads and normalizes `memory_usage_events`                                                            |
| `join.py`    | Groups events into sessions, recovers ranks, and connects citations to what was shown                 |
| `prior.py`   | The usage score, counts up to a point in time, the reranking, and the bootstrap and permutation tests |
| `age.py`     | Looks up when a memory was created, to control for age                                                |
| `store.py`   | The read-only database client                                                                         |
| `paths.py`   | Connection and output settings                                                                        |

## Before You Change the Method

- **Count only events before the session you score.** A count that includes later events scores a
  memory with the citation it is trying to predict, and reports a large, meaningless win.
- **Use the real `created_at` for age**, not the first event. The first event cuts off long
  histories, and does so more often for older memories. Age affects every comparison of how often a
  memory was shown.
- **Do not join on `(session_key, message_key)`.** The keys of a citation and an exposure can never
  match, because only the citation's includes `cited_ids`. The scripts connect them by memory and
  time. `extract.py` measures the overlap on every run, so you will see it if this changes.
- **Compare recovered ranks only within one kind of memory.** Sibyl records raw memories and graph
  entities in two calls, so their order says nothing across kinds. `whatif.py` drops a session whose
  two calls overlapped, because its order was not the order the agent saw. The study found three.
- **Know which question a statistic answers.** `bootstrap_ci_vs_zero` asks whether an arm beat the
  ranking that was served, which is what a release decision needs. `permutation_null` asks whether
  it beat a random score of the same strength. Random reordering makes a good ranking worse, so an
  arm can pass the second and still fail the first.
