# Agent Task Benchmark

This benchmark asks whether memory helps an agent finish coding tasks. A runner gives one frozen
task to a coding model, records everything the model does, and checks a separate copy of the final
workspace. Start here to run a task, read its evidence, or add tasks of your own.

Every attempt here is a **trusted development attempt**. The processes share one user account, so
nothing protects a result from a hostile process of that user. Receipts say so with
`sealed_isolation: false`. A passing attempt is not evidence that Sibyl improves task success.

| Path                                                  | What it has                                                                           |
| ----------------------------------------------------- | ------------------------------------------------------------------------------------- |
| `runner.py`, `manifest.py`                            | Run one task from a frozen manifest                                                   |
| `coding_controller.py`                                | The coding loop: OpenRouter, and one shell tool that runs in Docker                   |
| `json_oracle.py`                                      | [Checks programs](#grade-json-programs) that read and write JSON                      |
| `learning_run.py`                                     | [Signs finished attempts](#collect-signed-learning-episodes) and stores them in Sibyl |
| `sealed_evaluator.py`                                 | [Grades a sealed submission](#sealed-evaluator) once                                  |
| `transfer_report.py`, `sealed_report.py`              | Compare paired schedules of attempts                                                  |
| `corpus.py`, `corpus_manifest.py`, `corpus_families/` | Write repair tasks and turn them into a manifest                                      |
| [`development/`](development/README.md)               | Eight small tasks that ship with the runner                                           |
| `transfer_material/`                                  | Frozen tasks, used by `screen48` and other diagnostics                                |
| [`screen48/`](screen48/README.md)                     | A diagnostic with 48 cells: six tasks, four memory arms, two checkpoints              |

Run the tests with `moon run agent-task-test`. They call no model.

## Prepare the Runtime

You need Docker, an unprivileged user account, and a local image with the tools the task needs. The
controller never pulls an image, and accepts only an image ID. For a Python standard library or
shell task:

```sh
docker pull python:3.13.15-slim
docker image inspect python:3.13.15-slim --format '{{.Id}}'
```

The daemon must see the attempt's staging directory at the same absolute path as you do. If Docker
runs elsewhere, put attempt output on a shared filesystem. Both ordinary and
[rootless](https://docs.docker.com/engine/security/rootless/) Docker work.

Then write a `sibyl-agent-task-manifest-v1` manifest that freezes the image ID, the controller
script, the dependency lock, and the task inputs by SHA-256. This is the controller part. Replace
both digests with your own:

```json
{
  "controller": {
    "script": { "path": "coding_controller.py", "sha256": "<script digest>" },
    "args": [
      "--image",
      "sha256:<image digest>",
      "--docker",
      "/usr/bin/docker",
      "--tool-timeout",
      "60",
      "--memory-mb",
      "2048"
    ]
  },
  "controller_api_key_env": "OPENROUTER_API_KEY",
  "controller_model": "qwen/qwen3-coder-next",
  "controller_tools": ["shell"],
  "controller_budget": {
    "input_tokens": 100000,
    "output_tokens": 8000,
    "tool_calls": 20,
    "cost_usd": 0.1
  },
  "controller_timeout_seconds": 600
}
```

- **A different Docker socket.** Add `--docker-host` with a value such as
  `unix:///run/user/1000/docker.sock`. The runner gives each process a new home directory and an
  isolated `PATH`, so it does not see your Docker contexts, registry logins, or environment.
- **Fixed model providers.** Repeat `--provider-only`, for example
  `--provider-only parasail/bf16 --provider-only novita/fp8`. The controller then sends OpenRouter's
  `provider.only` list with `require_parameters=true`, and falls back only inside the list. These
  arguments are hashed in the manifest, so another route is another policy.
- **Check the providers first.** Each one must accept `seed`, `max_tokens`, `tools` and
  `tool_choice` (`auto` and `none`). OpenRouter's filter on parameter names does not prove that a
  provider supports each value. Use full endpoint names, and save the catalog and the provider that
  answered. A seed does not guarantee the same output. See
  [OpenRouter's routing guide](https://openrouter.ai/docs/guides/routing/provider-selection).

## Run an Attempt

This calls a paid model. Set `OPENROUTER_API_KEY` in the shell, and use a new output directory
outside the frozen inputs:

```sh
moon run agent-task-run -- \
  --manifest /path/to/frozen/manifest.json \
  --task task-id --arm arm-id \
  --output /path/to/new-attempt
```

Only the controller process gets the key. The checker and the tool containers never do. The provider
address is fixed, and redirects, HTTP proxies and request retries are off.

A tool container has no network, a read-only root filesystem, no extra capabilities, and one
writable mount: a disposable copy of the workspace. When it stops, the controller checks its changes
and copies them back. It refuses symlinks and special files. A command that fails is shown to the
model, including shell exits 125 to 127. A container that does not start is an operational failure.
On a timeout, the controller gets a short time to clean up before the runner kills it.

## Read the Evidence

The attempt directory holds the inputs, the request and result streams, the workspace inventories,
the checker's outcome, and `controller-trace.jsonl` with every model request, response and tool
call. Successful responses and tool output are also kept as original bytes in base64. Error bodies
are left out, because they can repeat credentials.

Know these limits when you read or plan an attempt:

- Token counts and cost come from the provider. If one is missing, it stays unknown and stops
  further paid calls.
- Output tokens are limited per request. Input tokens and cost are checked after a response, so one
  request can go over the limit.
- A tool call counts against the budget even when it is refused.
- The model sees the full tool output, so a large one can exceed the provider's context limit.
- A forced kill, or a daemon that is down, can leave a container behind.
- Trace hashes prove that bytes did not change. They do not prove who wrote them.

## Grade JSON Programs

A task can use JSON cases in place of a Python checker. The candidate program reads one JSON value
from stdin and writes one to stdout, and the host compares it with a private expected value. The
host never imports candidate Python.

Replace the task's `checker` object:

```json
{
  "schema_version": "sibyl-json-cli-oracle-v1",
  "oracle": { "path": "private/cases.json", "sha256": "<cases digest>" },
  "runtime": { "path": "runtime.py", "sha256": "<coding_controller.py digest>" },
  "evaluator": { "path": "oracle.py", "sha256": "<json_oracle.py digest>" },
  "argv": ["python", "app.py"],
  "image": "sha256:<image digest>",
  "docker": "/usr/bin/docker",
  "docker_host": "unix:///var/run/docker.sock",
  "timeout_seconds": 10.0,
  "memory_mb": 256
}
```

`runtime.py` and `oracle.py` are frozen copies of the installed `coding_controller.py` and
`json_oracle.py`. The runner compares their bytes with the installed files and never imports them.
The cases look like this:

```json
{
  "schema_version": "sibyl-json-cli-cases-v1",
  "cases": [{ "id": "double-positive", "input": { "value": 21 }, "expected": 42 }]
}
```

- Each case runs in a new container with the final submission mounted read-only. The container gets
  only the input of its case. Expected values stay on the host.
- An oracle file cannot also be a workspace, prompt, experience or memory-pack file. This check
  finds exact copies only. Keeping the cases private is up to you.
- The response must be one valid JSON value, without duplicate keys, non-finite numbers or trailing
  text. Whitespace and key order do not matter. Types and number format do: `42` is not `42.0`.
- A nonzero exit, a timeout, a malformed response, a wrong answer and a runtime failure each have
  their own status in `oracle-outcome.json`.
- The timeout in the checker object applies to each case, and the manifest's checker timeout to all
  of them together. Inspecting and removing containers can take longer.

## Collect Signed Learning Episodes

`agent-learning-run` runs a `learning` task, signs the outcome, transcript and episode, and stores
the episode in Sibyl as one private memory. A signature proves who issued the episode and that the
evidence belongs to it. It does not prove that the memory helps later tasks.

The manifest needs a `learning` task with a `sibyl-json-cli-oracle-v1` checker. The controller must
be the installed `coding_controller.py`, with `shell` as its only tool and `OPENROUTER_API_KEY` as
its credential. The controller and the checker must use the same image and the same Docker endpoint.

1. Print the policy of the manifest:

   ```bash
   moon run agent-learning-run -- policy --manifest /path/to/frozen/manifest.json
   ```

2. On the server, authorize the policy digest and experiment revision in `eval_issuers`, with the
   issuer's Ed25519 public key and organization.
3. Set `SIBYL_EVAL_API_TOKEN` to an API key of the person who will own the memory. It needs
   permission to write private memories, and its owner must be an owner or admin of the
   organization. Set `OPENROUTER_API_KEY` too. Neither one is printed or copied into a container.
4. Run the attempt. The signing key is a private file (mode `0600`) with 32 raw Ed25519 bytes:

   ```bash
   moon run agent-learning-run -- run \
     --manifest /path/to/frozen/manifest.json \
     --task learning-task --arm raw \
     --organization ORGANIZATION_ID --owner OWNER_PRINCIPAL_ID \
     --issuer learning-oracle --checkpoint 0 \
     --policy-sha256 APPROVED_POLICY_DIGEST \
     --signing-key /private/path/learning-oracle.key \
     --api-url https://sibyl.example.com/api/ \
     --output /path/to/attempts/learning-task-001
   ```

A failed task is still a learning outcome, and is signed with its real status. Operational failures,
incomplete traces, artifacts that do not match, and budget violations are never signed.

If the request to Sibyl fails or its response is lost, send it again. A retry calls no model and
needs no signing key:

```bash
moon run agent-learning-run -- admit \
  --api-url https://sibyl.example.com/api/ \
  --output /path/to/attempts/learning-task-001
```

Keep the complete output directory. A directory without `admission-bundle.json` cannot continue, so
start again in a new one. A retry cannot bring back a memory that was deleted or changed. Whatever
consolidates the memory later must load it and its current revision from Sibyl, and check again that
the source may be used.

## Sealed Evaluator

`SealedEvaluator` is a library that grades a trusted sender's submission against a registered,
sealed assignment. It fixes the first submission before it grades, returns the same signed receipt
for an exact retry, and refuses a changed submission.

- It never grades twice. After an interruption, it signs a complete outcome if one was saved.
  Without one, it records an unknown result and checks that the recorded container is gone. If it
  cannot check, the cell stays unfinished.
- Create the private state directory yourself before you construct the evaluator, outside any
  disposable workspace, and keep it when you replace the machine. The evaluator refuses to start
  without it.

This is one part of a sealed evaluation, not all of it. The library does not set up isolated
machines, prove isolation, build memory packs, pass on model requests, schedule tasks, or write the
paired report. Its receipts say `sealed_execution_qualified: false` and cannot be used as learning
episodes, and the runner refuses sealed tasks.
