# sibyl-core

The library behind [Sibyl](https://github.com/hyperb1iss/sibyl), shared memory for AI coding tools.
It has the data models, the SurrealDB knowledge graph, search, and the code that calls language
models. The Sibyl server and command line are built on it.

**Do you need this package?** To use Sibyl, no. Follow
[Installation](https://hyperb1iss.github.io/sibyl/guide/installation.html), which installs
everything. To write a client for a Sibyl server, use the
[REST API or MCP tools](https://hyperb1iss.github.io/sibyl/api/index.html). Install `sibyl-core` to
work on Sibyl itself, or to use its graph and search code inside your own Python program.

## Install

Needs Python 3.13 or later.

```bash
uv add "sibyl-core[graph,llm]"
```

The models need no extras. Other parts do:

| Extra        | Needed for                                                       |
| ------------ | ---------------------------------------------------------------- |
| `graph`      | The SurrealDB knowledge graph                                    |
| `llm`        | Calling language models (`sibyl_core.ai`), and OpenAI embeddings |
| `embeddings` | Gemini embeddings                                                |
| `bedrock`    | Claude and Cohere embeddings on Amazon Bedrock                   |
| `reranking`  | Models that run on your machine, for reranking and embeddings    |
| `graphrag`   | Finding clusters of related entities                             |
| `s3`         | Keeping backups and validation receipts in Amazon S3             |

## Usage

### Models

```python
from sibyl_core.models import Task, TaskStatus

task = Task(
    id="task_oauth",
    title="Implement OAuth",
    description="Add Google and GitHub sign-in",
    project_id="project_abc",
    status=TaskStatus.TODO,
)
```

### Graph Client

Every organization has its own database namespace, so every call names the organization with
`group_id`. Leave it out, and you read and write the wrong one.

```python
from sibyl_core.models import Entity, EntityType
from sibyl_core.services import get_graph_client
from sibyl_core.services.graph import EntityManager

client = await get_graph_client(group_id=str(org_id))
manager = EntityManager(client, group_id=str(org_id))

pattern = Entity(
    id="pattern_pool",
    entity_type=EntityType.PATTERN,
    name="Connection pooling",
    content="Open the pool once at startup and share it.",
)

await manager.create(pattern)  # Stores it, with an embedding for search by meaning
await manager.create_direct(pattern)  # Stores it without one, so no provider is called

entity = await manager.get("pattern_pool")
results = await manager.search(query="database connections", limit=20)
for entity, score in results:
    print(score, entity.name)
```

The client is a pool of connections, so queries for one organization can run at the same time. The
built-in database (a `surrealkv://` or `memory://` URL) gets a single connection, because it does
not detect two writes that conflict.

### Task Workflow

```python
from sibyl_core.tasks import TaskManager

tasks = TaskManager(entity_manager, relationship_manager)
await tasks.create_task_with_knowledge_links(task)
similar = await tasks.find_similar_tasks(task)
estimate = await tasks.estimate_task_effort(task)
```

### AI Substrate

`Extractor` returns structured data. `Generator` returns text.

```python
from pydantic import BaseModel

from sibyl_core.ai import Extractor, Generator, LLMSurface


class ExtractedFact(BaseModel):
    name: str
    summary: str


extractor = Extractor(ExtractedFact, surface=LLMSurface.CRAWLER)
fact = await extractor.extract("Extract one fact from this passage: ...")

generator = Generator(surface=LLMSurface.SYNTHESIS)
draft = await generator.generate("Summarize these notes: ...", max_tokens=512)
```

A **surface** is a kind of work: `crawler`, `memory`, `synthesis`, or `default`. Each can have its
own model.

## Entity Types

An entity is one record in the graph. There are 34 types, defined in
[`models/entities.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/models/entities.py).
[Entity Types](https://hyperb1iss.github.io/sibyl/guide/entity-types.html) explains when to use
each.

- **Work:** `task`, `epic`, `project`, `milestone`, `team`
- **Knowledge:** `pattern`, `episode`, `procedure`, `rule`, `guide`, `template`, `error_pattern`,
  `tool`, `language`, `topic`
- **Memory:** `decision`, `plan`, `idea`, `claim`, `artifact`, `session`, `note`, `preference`,
  `domain`
- **People and places:** `person`, `place`, `event`
- **Sources:** `source`, `document`, `passage`, `knowledge_source`, `config_file`, `slash_command`
- **Made by Sibyl:** `community`, a cluster of related entities

## Relationship Types

`RelationshipType` lists the links between entities, such as `BELONGS_TO`, `DEPENDS_ON`, and
`DERIVED_FROM`. Sibyl makes most of them itself.

### Predicates a writing agent can declare

Whoever saves a memory can declare five kinds of link. Put the word before the ID, in `related_to`:

```python
related_to = ["supersedes:decision_0a1b"]
```

The new memory comes first in the sentence, so this reads "the new memory supersedes
`decision_0a1b`".

| Declaration    | Link          | Meaning                                         |
| -------------- | ------------- | ----------------------------------------------- |
| `supersedes:`  | `SUPERSEDES`  | Replaces the target, which is now out of date   |
| `contradicts:` | `CONTRADICTS` | Says the opposite of the target                 |
| `requires:`    | `REQUIRES`    | Depends on the target being true, or done first |
| `supports:`    | `SUPPORTS`    | Is evidence for the target                      |
| `decides:`     | `DECIDES`     | Settles the question the target raises          |

An ID alone makes a plain `RELATED_TO` link. Any other word is read as part of the ID, without an
error. The same declarations work in the MCP `add` and `remember` tools and in `POST /api/entities`.
[`models/relations.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/models/relations.py)
explains why these five.

## Configuration

Settings come from environment variables that start with `SIBYL_`:

```bash
# Where data is stored. Without a URL or a directory, it stays in memory
# and is lost when the program ends.
SIBYL_SURREAL_URL=ws://127.0.0.1:8000/rpc
SIBYL_SURREAL_USERNAME=root
SIBYL_SURREAL_PASSWORD=...
# SIBYL_SURREAL_DATA_DIR=/path/to/data   # Built-in database, instead of a URL

# Language model
SIBYL_LLM_PROVIDER=anthropic             # anthropic, openai, gemini, or bedrock
SIBYL_LLM_MODEL=claude-haiku-5-5
SIBYL_ANTHROPIC_API_KEY=...

# A different model for one surface
SIBYL_LLM_SYNTHESIS_MODEL=claude-sonnet-5-5

# Embeddings for the graph
SIBYL_GRAPH_EMBEDDING_PROVIDER=openai    # openai, gemini, bedrock, or local
SIBYL_GRAPH_EMBEDDING_MODEL=text-embedding-3-small
SIBYL_GRAPH_EMBEDDING_DIMENSIONS=1024
SIBYL_OPENAI_API_KEY=...
```

A model call waits 60 seconds for an answer, or 600 on the `memory` surface, which sends large
requests. `SIBYL_LLM_TIMEOUT_SECONDS` replaces both. If you set it, also set
`SIBYL_LLM_MEMORY_TIMEOUT_SECONDS` to keep the longer wait there.

[Environment Variables](https://hyperb1iss.github.io/sibyl/deployment/environment.html) lists every
setting, and says what to do before you change an embedding model.

## Structure

```
src/sibyl_core/
├── models/            # Entities, tasks, projects, context packs, synthesis
├── services/          # Graph managers, memory, reflection, synthesis
├── retrieval/         # Search, ranking, and context packs
├── tools/             # What the MCP tools do
├── tasks/             # Task workflow, estimates, dependencies, consolidation
├── ai/                # Language models: registry, providers, Extractor, Generator
├── embeddings/        # Embedding providers
├── backends/surreal/  # SurrealDB connection and schema
├── memory_pipeline/   # Rules shared by saving and retrieving memories
├── projection/        # Builds graph entities from raw memories
├── auth/              # Tokens, password hashing, and who may read a memory
├── migrate/           # Migration archives
├── export/            # Writes memories to files
├── evals/             # Retrieval benchmarks
└── audit/             # Audit events
```

## Development

From a checkout of the repository, with [moon](https://moonrepo.dev):

```bash
moon run core:test        # Tests
moon run core:lint        # Lint
moon run core:typecheck   # Type check
```

Set `SIBYL_MOCK_LLM=true` to replace the embedding provider with a fake one that needs no key.

These measure search quality. The last two only read, and need a running server:

```bash
moon run core:bench-retrieval   # On fixed test data
moon run core:bench-live        # Search on your server
moon run core:bench-context     # Context packs on your server
```

**Adding a language model provider.** Add it to `sibyl_core.ai.providers`, `sibyl_core.ai.registry`,
and `LLMProviderName`, then to the server's settings schemas, and add a live check to
`scripts/llm/verify_registry.py`.

### Completed Validation Receipt Recovery

When a model finishes checking a memory, Sibyl writes the result to an encrypted file, called a
validation receipt, before it saves it to the database. If the database is down at that moment, the
result is recovered from the receipt, and the model is not called and paid for a second time.

Receipts go to `~/.sibyl/validation-receipts`. Set `SIBYL_VALIDATION_RECEIPT_DIR` to another
directory, or `SIBYL_VALIDATION_RECEIPT_URL` to an S3 location. For anyone running a server:

- Every API and worker process must see the same receipts, also after a restart. A process that
  cannot find a receipt refuses to repeat the work.
- Back up receipts together with the database. The key for each receipt is in the database, so one
  is useless without the other.
- A receipt is deleted once the database has the result. If the source memory is purged, its key is
  erased, and the receipt can no longer be read.
- If the process stops after the model answers and before the receipt is written, or both stores are
  lost, Sibyl records the outcome and cost as unknown. It does not call the model again by itself.

[Environment Variables](https://hyperb1iss.github.io/sibyl/deployment/environment.html) has the
settings, and the
[Helm chart page](https://hyperb1iss.github.io/sibyl/deployment/helm-chart.html#durable-validation-receipts)
has the Kubernetes and S3 setup.

## License

[Apache 2.0](https://github.com/hyperb1iss/sibyl/blob/main/LICENSE)
