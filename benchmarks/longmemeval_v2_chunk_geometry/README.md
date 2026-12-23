# Chunk Geometry Measurements

These scripts measured how Sibyl should cut a long page state into searchable pieces. Read this file
to learn what the measurements showed, or to run them again before you change the cutter
(`packages/python/sibyl-core/src/sibyl_core/projection/slicing.py`).

They answered one question for Sibyl 1.2: should a bounded piece of a page be an entity of its own?
The answer was yes, and it shipped as `EntityType.PASSAGE`.

| Finding                                                                                                                                                                                                                  | Evidence             |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------- |
| A cut never went through an answer: in 31,244 of 31,244 places where an answer phrase appears, one slice holds the whole phrase                                                                                          | `stage0d`            |
| Three neighboring passages expose as much as the whole state: 95.5% of enterprise questions and 100% of web questions                                                                                                    | `stage0e`, `stage0h` |
| One passage alone exposes 93.2% and 97.9%                                                                                                                                                                                | `stage0e`            |
| In combined search, passages rank worse than whole states unless they carry the goal of their trajectory. With it they reach 0.727 and 0.812, against 0.682 and 0.792 for whole states, at an equal number of characters | `stage1`             |
| The headings above a passage are the expensive part of its header: 11.5% of the text, 134 characters on average. Keeping the last two would cost 3.9%. That cap was calculated, never tested                             | `stage0f`            |

**These are results for one point in time.** They describe the code and the corpus of Sibyl 1.2, on
44 enterprise and 48 web questions whose evidence could be measured. With so few questions, one
question moves a result by about two points.

In this directory, **slice** means a piece of text cut from one state. In other files under
`benchmarks/`, such as `longmemeval_v2_diagnostic_slice.json`, it means a subset of the dataset. The
scripts slice a state, and the entities that result are passages.

## Run It Again

These are manual research scripts. No moon task runs them, CI only lints them, and there is no small
fixture. They need two large sets of files that are not in git:

| Files                        | Default location                                 | Override             | Used by                                     |
| ---------------------------- | ------------------------------------------------ | -------------------- | ------------------------------------------- |
| Frozen chunk catalogs        | `.moon/cache/evals/lme-v2-two-typed-29526606329` | `SIBYL_A1_EVAL_ROOT` | every stage                                 |
| Full LongMemEval-V2 download | `.moon/cache/benchmarks/longmemeval-v2-full`     | `SIBYL_A1_DATA_ROOT` | `stage0d` to `stage0g`, `stage1`, `stage1b` |
| Where reports go             | `out/` in this directory                         | `SIBYL_A1_OUT`       | every stage                                 |

`moon run bench-longmemeval-v2-download` gets the second. If the catalogs are gone, they have to be
built again before anything here runs. A git worktree does not share `.moon/cache` with the main
checkout, so set both variables there:

```bash
export SIBYL_A1_EVAL_ROOT=/path/to/.moon/cache/evals/lme-v2-two-typed-29526606329
export SIBYL_A1_DATA_ROOT=/path/to/.moon/cache/benchmarks/longmemeval-v2-full

python benchmarks/longmemeval_v2_chunk_geometry/stage0c.py   # the cheapest check
python benchmarks/longmemeval_v2_chunk_geometry/stage0h.py   # about 25 seconds
python benchmarks/longmemeval_v2_chunk_geometry/stage1.py    # needs the machine learning packages
```

The scripts for stages 0 and 2, and `summarize.py`, need only the Python standard library. `stage1b`
also needs `numpy`, `scipy` and `scikit-learn`. `stage1` needs those plus `sentence-transformers`
and `torch`. None of them is a dependency of the project.

**How to read the result.** Each stage writes its own `out/*_report.json` over the committed one.
With the same corpus, `stage0c`, `stage0e`, `stage0f` and `stage0h` give the same bytes, so
`git diff` shows nothing. A difference means that the corpus, the cutter or a threshold changed. Set
`SIBYL_A1_OUT` to compare without touching the committed reports.

`stage1_report.json` is not committed, because of its size. `out/stage1_summary.txt` has its main
numbers. `out/STAGE1_PREREGISTRATION.md` was written before `stage1.py` first ran, and fixes the
decision rule. Read it before you reinterpret a stage 1 number.

To try another embedding model, change the encoder in `stage1.py`. Keep the other arms and the
character budgets, so that the results stay comparable.

## What Each Stage Measures

| Script         | Measures                                                                                                                                     |
| -------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `stage0.py`    | Size, number, header cost and cut depth of the slices, and how many questions they expose. The slowest of the stage 0 scripts                |
| `stage0b.py`   | How often a cut separates related lines, on synthetic data as well as real evidence                                                          |
| `stage0c.py`   | Whether slices stay inside the size limits, and whether subtrees survive in one slice                                                        |
| `stage0d.py`   | The best possible exposure over all 451 questions: whole state, whole chunk, one slice, and a slice with its neighbor                        |
| `stage0e.py`   | Exposure for windows of 1, 2, 3 and 5 slices                                                                                                 |
| `stage0f.py`   | What the headings in a slice's header cost                                                                                                   |
| `stage0g.py`   | The first cutting rules against the second                                                                                                   |
| `stage0h.py`   | The `stage0e` windows again, cut the way production cuts                                                                                     |
| `stage1.py`    | Ranking: whole states, slices, and slices with their goal, with keyword, vector and combined search                                          |
| `stage1b.py`   | Whether the keyword result for whole states depends on the goal text at their start. It barely does. The cause is the length of the document |
| `stage2.py`    | How many passages from one trajectory a pack should hold, and how many candidates to read                                                    |
| `summarize.py` | Writes `out/stage1_summary.txt`                                                                                                              |

`slicer.py` is the first cutter and `slicer_v2.py` the second. `chunkparse.py`, `corpus.py` and
`paths.py` are shared helpers. Each script finds `benchmarks/longmemeval_v2_diagnostics.py` from its
own location, so moving this directory breaks that import.

## Do the Results Hold in Production?

Stages 0 to 0g cut a whole state. Production cuts one evidence part at a time, and a window of
passages never crosses from one part into the next. That matters for a lot of data: 4,874 of 6,387
enterprise parts (76.3%) and 3,693 of 4,609 web parts (80.1%) belong to a state that was split.

`stage0h` measured both ways, and **the results are identical at every width**:

| Window     | 1      | 2      | 3      | 5      |
| ---------- | ------ | ------ | ------ | ------ |
| enterprise | 0.9318 | 0.9318 | 0.9545 | 0.9545 |
| web        | 0.9792 | 1.0    | 1.0    | 1.0    |

The reason is that no question needs two parts. All 42 enterprise and 48 web questions with their
evidence in one state have it in one part. The other two enterprise questions have no single state
with the evidence, which no window can fix.

As a control, the script also creates pairs that do cross a boundary. Whole-state windows covered
all 2,555 enterprise and 1,623 web pairs, and production windows covered none. So the script can see
a loss, and found none on the real questions.

The gain from one passage to three is a single question in each domain.

## How Many Passages Should a Pack Hold?

`stage2` composes the pack a reader would get, with 28 items and 48,000 characters, on 84,968
enterprise and 65,573 web passages.

**A limit per trajectory only costs text.** The best possible exposure stops growing at 2 passages
per trajectory, because 41 of 44 enterprise and 47 of 48 web questions need a single passage:

| Limit per trajectory                     | 1      | 2      | 4      | 8      | 16     | none   |
| ---------------------------------------- | ------ | ------ | ------ | ------ | ------ | ------ |
| Best possible exposure, enterprise       | 0.9318 | 0.9545 | 0.9545 | 0.9545 | 0.9545 | 0.9545 |
| Best possible exposure, web              | 0.9792 | 1.0    | 1.0    | 1.0    | 1.0    | 1.0    |
| Average characters in a pack, enterprise |        | 7,487  | 14,456 | 27,683 | 40,676 | 45,630 |
| Average characters in a pack, web        |        | 18,485 | 26,365 | 33,391 | 39,308 | 39,976 |

A low limit does not add variety either. The first pass already takes one passage from every
trajectory it found, so the average number of trajectories is 1.73 (enterprise) and 7.79 (web) at
every limit. The recommendation was `--max-chunks-per-trajectory 50`, which leaves the character
budget as the only limit.

**Reading more candidates keeps helping.** Exposure with keyword search only, at a limit of 8 per
trajectory:

| Candidates | 8      | 16     | 24     | 28     | 50     |
| ---------- | ------ | ------ | ------ | ------ | ------ |
| enterprise | 0.1364 | 0.1591 | 0.1818 | 0.1818 | 0.2045 |
| web        | 0.0833 | 0.1042 | 0.1250 | 0.1458 | 0.1667 |

The recommendation was `--search-limit 50`, the maximum. Keyword search is the weakest way to rank
passages, so read these numbers as a floor.

Before you compare passages with whole states in a paid run, know that:

- 48,000 characters is not an equal budget. The whole-state renderer may use 60,000. At 60,000 a
  passage pack holds 58,596 enterprise and 57,257 web characters.
- Up to three distilled notes are placed first and use the same budget. Their size on this corpus
  was not measured.
- `--neighbor-stitch-items` does nothing for passages, because it needs an index that they do not
  carry.
- `_select_diverse_results` in the adapter drops passages over the limit and does not fill the gap.
  If its key for a state ever recognizes `observation_ordinal`, a pack would hold only one passage
  per state.

## Traps in the Code

- **`slicer.py` does not do all that its docstring says.** It checks no lower limit: `TARGET_LO` is
  never read, and 29.47% of enterprise slices are under 600 characters. It does not search for the
  shallowest depth either. It packs siblings, and goes one level down only when a subtree is over
  `HARD_MAX`.
- **`Slice.reason` has other values than its annotation.** They are `multi-subtree`,
  `single-subtree` and `oversize-leaf`.
- **`MAX_PREPEND_CHARS` in `slicer_v2.py` is never used.** The real limit is the check of the
  combined size against `HARD_MAX`, which brought the longest slice from 4,103 to 2,064 characters.
- **The largest change in `slicer_v2.py` is that it fills small slices.** That brought slices under
  600 characters from 29.5% to 23.8%, and slices per state from 24.97 to 23.13.
- **`any_two_slices_same_state` in `stage0e` is not an upper limit.** It leaves out questions that
  one slice already answers, so it can be lower than `window_1`.
- **`url_over_120_char_header_budget_pct` in `stage0f` measures the raw URL.** The header itself is
  never over 120 characters.
- **Vector search on slices beats whole states only for enterprise.** On web, at the same number of
  characters, slices reach 0.646 and whole states 0.708.
