---
title: Retrieval System Architecture
description: How Sibyl's hybrid graph, vector, and full-text retrieval path works
---

# Retrieval System Architecture

This page is for people who work on Sibyl or want to know exactly how it ranks memories. It follows
a query from the request to the ranked results, and describes the data the query runs against.

If you want to use search, read [Semantic Search](../guide/semantic-search.md). For how retrieval is
measured, read [LongMemEval-S](../testing/longmemeval.md).

## System At A Glance

Sibyl stores three kinds of searchable data in one SurrealDB database, which does the graph
traversal, vector search, and full-text search:

1. **Graph memory.** Entities and the relationships between them.
2. **Raw memory.** The original text of each capture and imported document. Entities refer back to
   the raw memories they came from.
3. **Crawled documents.** Pages from [crawled sources](../guide/sources.md), split into chunks.

There are two main ways to search them:

| Entry point                                              | Searches                                 | Returns                    |
| -------------------------------------------------------- | ---------------------------------------- | -------------------------- |
| `POST /api/search`, MCP `search`                         | Graph, raw memory, and crawled documents | A flat, ranked list        |
| `POST /api/context/pack`, MCP `context`, `sibyl context` | Graph and raw memory                     | A context pack in sections |

## The Isolation Model

Every organization has its own SurrealDB namespace for its graph, named `org_<uuid_hex>`. Raw
memories, crawled documents, and accounts are in two namespaces shared by all organizations.

```
SurrealDB
├── ns: org_a1b2c3d4...   ← organization A: entities, relationships
├── ns: org_e5f67890...   ← organization B: entities, relationships
├── ns: sibyl_content     ← raw memories and crawled documents, scoped by organization_id
└── ns: sibyl_auth        ← accounts and permissions, scoped by organization_id
```

What follows from this:

- **A missing filter in a graph query cannot leak another organization's graph.** The organization
  decides which namespace the query runs in.
- **The shared namespaces depend on filters.** Every query there must keep its `organization_id`
  condition, and the table permissions and API checks must stay in place.
- **Deleting an organization has two parts:** clear its graph namespace, and delete its rows from
  the shared namespaces.
- **Each organization has its own connection pool.** `get_surreal_graph_client(group_id)` returns
  it, and queries within one organization run concurrently. An embedded database is limited to one
  connection, because the embedded engine does not detect conflicting writes.

Every graph operation needs a `group_id`, the organization's ID. There is no default organization.

## The Write Path

### Creating an Entity

`POST /api/entities` queues the write and returns. With `?sync=true` it waits until the entity is
stored. If the queue is unavailable, the server writes the entity before it responds.

- An `entity` record holds the name, content, type, scope, and source, plus a `name_embedding`
  vector.
- A `relates_to` record holds a relationship's type and a sentence describing it, plus a
  `fact_embedding` vector.
- Content is limited to 50,000 characters. Longer content is rejected.
- Content over about 2,000 characters is also split into `passage` entities linked to the original,
  so that one section of a long memory can match on its own.

### Enriching It

Two further steps add to the graph:

- **Memory projection** derives small `topic`, `claim`, `event`, and `preference` entities from the
  text, using fixed rules.
- **LLM extraction** finds entities and relationships with a language model. It runs in a background
  job and is off by default. Turn it on with `SIBYL_AUTO_EXTRACT_ENTITIES`.

Writes never wait for LLM extraction, and retrieval does not depend on it.

## The Search Path

### Candidate Sources

A context pack (`context_search` in
[`retrieval/search.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/retrieval/search.py))
collects candidates from eight signals:

| Signal            | Looks in                       | Finds                                                   |
| ----------------- | ------------------------------ | ------------------------------------------------------- |
| Raw recall        | Raw memories                   | Matching text and similar meaning in the original words |
| Exact key         | Retrieval keys                 | Memories saved under a key that the query contains      |
| Node full-text    | Entity names and content       | Matching words                                          |
| Episode full-text | `episode` records              | Matching words                                          |
| Edge full-text    | Relationship facts             | Matching words                                          |
| Node vector       | `entity.name_embedding`        | Entities with a similar meaning                         |
| Edge vector       | `relates_to.fact_embedding`    | Relationships with a similar meaning                    |
| Graph expansion   | Relationships of the best hits | Direct neighbors                                        |

The text and vector lookups run at the same time. Sibyl then removes superseded and retired
memories, and expands the graph from the strongest candidates that remain.

Vector search uses an HNSW index, an approximate nearest-neighbor index, built with `efc=150` and
`m=12`. The query-time `ef` is at least 40 and rises with the number of candidates requested.

`hybrid_search`, in
[`retrieval/hybrid.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/retrieval/hybrid.py),
is the graph part of `/api/search`. It takes its seeds from entity vector and full-text search, then
follows relationships up to two steps out. Each relationship type has its own weight. The endpoint
then combines the graph results with results from raw memory and crawled documents.

### Fusion

Scores from different lookups cannot be compared directly, so Sibyl merges the lists by position
with **reciprocal rank fusion** (RRF): each list gives an item `1 / (60 + rank)` points, and the
points add up. An item near the top of several lists wins.

`SIBYL_FUSION_BACKEND` chooses where context packs do this: `python_rrf`, the default, or
`surreal_rrf`, which uses SurrealDB's `search::rrf()`. The Python version is in
[`retrieval/fusion.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/retrieval/fusion.py).

### Boosts

A context pack then adjusts the fused scores:

| Condition                                      | Effect      |
| ---------------------------------------------- | ----------- |
| Raw memory                                     | × 1.4       |
| Matched an exact key                           | × 1.4       |
| Task in `doing`, `in_progress`, or `review`    | × 1.3       |
| Belongs to the current project                 | × 1.2       |
| Found by graph expansion and by another signal | Up to × 1.2 |
| Recent                                         | Up to × 1.5 |
| Found only by graph expansion                  | × 0.45      |

Older memories also lose score gradually, down to a floor of 10%. Memories that agents use and cite
fade more slowly, and memories reported as misleading fade faster. If the query names a date,
closeness to that date replaces the decay.

`hybrid_search` applies the × 0.45 and the decay, and not the other boosts in the table. It can also
rerank with a cross-encoder model, which is off by default (`SIBYL_RERANK_ENABLED`).

### Ranking

Both paths finish with the same ranker, `rank_items_by_query_coverage` in
[`retrieval/query_ranking.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/retrieval/query_ranking.py).
It reorders the list by how well each candidate's text covers the query, using fixed rules and no
language model. It then runs a second time on its own output, and keeps that result only if the top
of the list improves without the top ten losing coverage.

The ranker does nothing when the query has fewer than two keywords or there are fewer than two
candidates.

## Query-Aware Evidence Ranking

Each candidate's final score is a weighted sum. The position it already held after fusion carries
the most weight, so the ranker adjusts the order more often than it overturns it. The other signals
are:

- **Quoted text.** Whether the candidate contains a phrase the query put in quotes.
- **Keyword overlap.** How many of the query's words appear, with rare words counting more.
- **Best segment.** The strongest match within a short stretch of the text.
- **Phrases.** Query words that appear next to each other.
- **What the user said.** In a stored conversation, matches in the user's own messages.
- **What the assistant said.** Used when the query asks about it, as in "what did you recommend".
- **Personal statements.** Phrases such as "I recently", "I bought", or "my favorite".
- **Preferences.** Phrases such as "I prefer" or "I like", for queries that ask about preferences.
- **Dates.** How close the candidate is to a date the query names.
- **Question shape.** See the next section.

The LongMemEval benchmark calls the running API, so it measures this same ranker.

## Typed Query Frames

Some questions need more than similar text. "How many workshops did I attend" needs every workshop,
and five memories about the same one do not answer it. The ranker recognizes these question shapes
by their wording:

| Shape               | Recognized by                                                        |
| ------------------- | -------------------------------------------------------------------- |
| Counting or listing | "how many", "how much", "total number", "order of"                   |
| Time                | "ago", "before", "after", "first", "last", "recently"                |
| Earlier answers     | "you said", "you recommended", "remind me", "previous conversation"  |
| Things made         | "wrote", "generated", or "built", with a word for what was made      |
| Actions             | Buying, building, fixing, attending, presenting, volunteering, using |
| Brands              | Which brand of something is used                                     |
| Frequency           | How often something happens                                          |
| Recommendations     | A request for a suggestion, matched to stated preferences            |

These rules are handwritten, and they were developed by studying failures on the LongMemEval
benchmark. They match the wording of a question, never a benchmark case ID, and questions phrased in
other ways get no help from them.

## Stabilization

For most queries, the ranker sorts by the final score. For some question shapes it is more careful:
it starts from the original top five and lets a lower candidate in only when that candidate has
clear evidence, and either beats an item in the top five by a set margin or replaces one with weak
evidence.

| Query                         | How the top five can change                                           |
| ----------------------------- | --------------------------------------------------------------------- |
| Preference                    | As above, and the first result is protected if its evidence is strong |
| Counting or listing           | Only items with weak evidence can be replaced                         |
| Something made                | As above, and items with strong evidence move to the front            |
| Time, with a date             | As above                                                              |
| Time, without a date          | No item is replaced. The five can change order                        |
| Recommendation or stated fact | An item is replaced only by a close match to a fact the user stated   |

For any query with a quoted phrase, if no top-five result contains the whole phrase, the best
candidate that does replaces the lowest-scoring one.

## Embeddings

These are the defaults for graph memory:

| Setting             | Value                       |
| ------------------- | --------------------------- |
| Provider            | OpenAI                      |
| Model               | `text-embedding-3-small`    |
| Dimensions          | 1024                        |
| Entity vector       | `entity.name_embedding`     |
| Relationship vector | `relates_to.fact_embedding` |
| Query timeout       | 5 seconds                   |
| Write timeout       | 20 seconds                  |

The provider can be OpenAI, Gemini, Amazon Bedrock, or a local model. The model's own default is
1536 dimensions. Sibyl asks for 1024 to keep the vector index smaller. Crawled documents have
[separate settings](../deployment/environment.md#embeddings).

If the provider fails or times out during a search, Sibyl continues with the text lookups and
returns what they find.

::: tip No LLM does not mean no API calls

Retrieval uses no language model, but with a hosted provider the embedding API is called when a
memory is written and when a query is embedded. Choose the `local` provider to avoid that for graph
memory.

:::

## Diagnostics

| To see                                 | Use                           |
| -------------------------------------- | ----------------------------- |
| Server, queue, and embedding state     | `sibyl debug status`          |
| Recent errors                          | `sibyl logs tail -l error`    |
| How each item in a context pack ranked | `sibyl context "..." --audit` |
| What is stored                         | `sibyl debug query "..."`     |

These log events point at retrieval problems:

- `surreal_query_failed`: a database query failed.
- `surreal_query_slow`: a query was slow but succeeded.
- `graph_embedding_failed` and `vector_embedding_failed`: the embedding provider failed or timed
  out.

## Related

- [Semantic Search](../guide/semantic-search.md): how to use search
- [LongMemEval-S](../testing/longmemeval.md): the retrieval benchmark
- [Benchmark Methodology](../testing/benchmark-methodology.md): how Sibyl is evaluated
- [Why SurrealDB](../guide/why-surreal.md): why one database does all of this
