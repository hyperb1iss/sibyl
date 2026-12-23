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

## Entities and Relationships

An entity is one record in the graph, and a relationship links two of them. The types are defined in
[`models/entities.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/models/entities.py)
as `EntityType` and `RelationshipType`, and
[The Knowledge Graph](https://hyperb1iss.github.io/sibyl/guide/knowledge-graph.html) explains when
to use each.

Sibyl makes most links itself. Whoever saves a memory can declare five kinds, with a word before the
ID, as in `related_to = ["supersedes:decision_0a1b"]`: `supersedes`, `contradicts`, `requires`,
`supports`, and `decides`. An ID alone makes a plain `RELATED_TO` link. **Any other word is read as
part of the ID, without an error.**
[`models/relations.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/models/relations.py)
says how each one affects search, and why there are only five.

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

## How the Code Is Organized

```
src/sibyl_core/
├── models/            # Entities, relationships, tasks, projects, context packs
├── services/          # Graph managers, memory, reflection, synthesis
├── retrieval/         # Search and ranking
├── tools/             # What the MCP tools and the REST API do, such as search and context
├── memory_pipeline/   # Rules shared by saving and retrieving memories
├── projection/        # Builds graph entities from raw memories
├── tasks/             # Task workflow, estimates, dependencies
├── ai/                # Language models: registry, providers, Extractor, Generator
├── embeddings/        # Embedding providers
├── backends/surreal/  # SurrealDB connection and schema
├── storage/           # Interfaces and models for graph storage
├── auth/              # Tokens, password hashing, and who may read a memory
├── network/           # Safe fetching of outside URLs
├── logging/           # Log format and colors
├── migrate/           # Migration archives
├── export/            # Writes memories to files
├── evals/             # Retrieval benchmarks
├── audit/             # Audit events
└── utils/             # Small helpers
```

[How Recall Works](https://hyperb1iss.github.io/sibyl/architecture/retrieval-system.html) follows a
query through `retrieval/`.

## Development

First [set up a checkout](https://github.com/hyperb1iss/sibyl/blob/main/CONTRIBUTING.md). Then, from
the root of the repository:

```bash
moon run core:check             # Lint, type check, and tests
moon run core:test              # Only the tests. No server needed
moon run core:bench-retrieval   # Search quality, on fixed test data
moon run core:bench-live        # Search quality, on your running server (read-only)
moon run core:bench-context     # Context pack quality, on your running server (read-only)
```

Set `SIBYL_MOCK_LLM=true` to replace the embedding provider with a fake one that needs no key.

**Adding a language model provider.** Add it to `sibyl_core.ai.providers`, `sibyl_core.ai.registry`,
and `LLMProviderName`, then to the server's settings schemas, and add a live check to
`scripts/llm/verify_registry.py`.

**Paid model answers are saved before the database write.** When a model finishes checking a memory,
Sibyl first writes the result to an encrypted file, called a validation receipt. If the database is
down at that moment, the result is recovered from the receipt, and the model is not called again. If
the process stops before the receipt is written, Sibyl records the outcome and cost as unknown, and
does not repeat the call by itself.
[Validation Receipts](https://hyperb1iss.github.io/sibyl/deployment/environment.html#validation-receipts)
says where they are kept and what an operator must share and back up.

## License

[Apache 2.0](https://github.com/hyperb1iss/sibyl/blob/main/LICENSE)
