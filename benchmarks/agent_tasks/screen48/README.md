# screen48

screen48 is a diagnostic of whether Sibyl's consolidated memories help a model solve coding tasks.
It runs 48 cells: six development tasks in two families (`interval_capacity` and `utf8_framing`),
four memory arms (`native`, `raw_retrieval`, `strong_summary`, `no_memory`), and two checkpoints. At
checkpoint 0, nothing has been consolidated. Checkpoint 1 follows one complete, ordinary
consolidation cycle over the 233 admitted captures.

It reports observations, not a score. The tasks come from
[`transfer_material/`](../transfer_material), and attempts run through the
[agent task runner](../README.md).

| Path              | What it does                                                                                                                                                                                             |
| ----------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `contract.py`     | The fixed policy: tasks, arms, budgets, headers, material bindings                                                                                                                                       |
| `material/`       | Frozen policy inputs, the layout of the 233 sources, the summary library                                                                                                                                 |
| `schedule/`       | The frozen schedule of 48 cells, and the task bindings                                                                                                                                                   |
| `cycle.py`        | Runs Sibyl's own consolidation job until every original capture is finished                                                                                                                              |
| `checkpoints.py`  | Takes the inventory of memories at a checkpoint and prepares its packs                                                                                                                                   |
| `recall/`         | Prepares packs through Sibyl's own recall and search. `episode_render.py` shows a pinned episode as quoted historical evidence, never as JSON that looks like a transcript. Its version is in every pack |
| `materialize.py`  | Writes manifests with one task and one checkpoint each                                                                                                                                                   |
| `launcher.py`     | Claims the budget of the whole schedule, then runs each cell once and keeps a receipt                                                                                                                    |
| `observation.py`  | Writes the report over the 48 cells                                                                                                                                                                      |
| `headroom.py`     | Measures what the model solves without memory on the rest of the material. It needs at least 5 known outcomes for each task. The default is 10, the first count at which it can report headroom          |
| `probe.py`        | Runs every arm on one task that the model does not solve reliably without memory. It needs a `headroom.json` that measured the task                                                                      |
| `intervention.py` | Changes which learned item a pack contains, for one task, to show why an arm helped                                                                                                                      |
| `devbox/`         | Staging, preflight and phase runners for a remote host                                                                                                                                                   |
