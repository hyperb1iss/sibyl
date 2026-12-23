# Development Coding Tasks

These eight small Python repositories are ready-made tasks for the
[agent task runner](../README.md). Use them to try a model, a tool or a memory setup. Do not use
them to report a score: they are exposed development material, not held-out tasks.

Each repository has a broken implementation, a written contract, and public tests that need only the
Python standard library. A separate checker also tests cases that a partial fix can miss. The tasks
come in pairs whose contracts look alike but need different fixes:

| Family                 | First contract                                 | Second contract                        |
| ---------------------- | ---------------------------------------------- | -------------------------------------- |
| Configuration presence | Preserve explicit falsey overrides             | Treat a null patch value as deletion   |
| Pagination             | Preserve zero and empty-string cursors         | Advance offsets through filtered pages |
| Time boundaries        | Compare half-open windows as absolute instants | Include both entitlement dates         |
| Event ordering         | Select the greatest version per key            | Apply every delta in arrival order     |

For example, choosing the newest event is right for versioned snapshots, and loses required
increments in an ordered stream of deltas.

## Use a Task

`tasks.json` holds the definitions in the runner's `Task` format, with paths and SHA-256 digests
relative to this directory. Copy the files a task names into a frozen experiment directory, and
include its definition in the manifest. Give the candidate only the task's `workspace` files. The
checker stays outside.

Do not edit or reformat the files in `tasks/`, the READMEs there included. `tasks.json` pins them by
digest.

## Check the Tasks

```sh
moon run agent-task-test -- -k development_corpus
```

For each task, this checks that the original repository fails, a complete repair passes, and a
plausible partial repair passes the public tests but fails the checker. It calls no model. It shows
that the tasks tell those repairs apart, and nothing about a model or about learning.

The checker runs candidate Python as your own user, so this is not isolation. Before you compare
memory setups, freeze separate task families for learning and for the held-out test.
