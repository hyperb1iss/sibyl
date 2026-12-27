---
title: How Recall Works
description:
  How Sibyl finds and ranks memories, from the question an agent asks to the ordered results
---

# How Recall Works

This page follows one query through Sibyl, from the question an agent asks to the ordered results.
It is for people who change retrieval code, and for anyone who needs to know why one memory ranked
above another. You do not need to have read the code.

To use search, read [Semantic Search](../guide/semantic-search.md). For how retrieval is measured,
read [LongMemEval-S](../testing/longmemeval.md).

## One Query, Start to Finish

An agent runs `sibyl context "OAuth callback fails after login" --intent debug`. The server:

1. **Chooses what to look for.** The intent decides the sections of the answer and the types of
   memory they hold. For `debug` they start with known problems and procedures.
2. **Collects candidates** from seven lookups at once: matching words, similar meaning, and exact
   keys, over entities, relationships, and original text.
3. **Removes what the reader must not see:** memories outside their permissions, and memories that
   were retired or replaced.
4. **Follows relationships** one step out from the strongest candidates that are left.
5. **Merges the lists by position,** so a memory that several lookups found rises.
6. **Adjusts the scores** for the current project, active tasks, and age.
7. **Reorders the list** by how well each memory's text covers the question.
8. **Fills the sections** with the best items.

No step uses a language model. An embedding model is used once, to turn the question into a vector.

There are two ways in, and they share steps 3, 5, and 7:

| Entry point                                              | Searches                                 | Returns                    |
| -------------------------------------------------------- | ---------------------------------------- | -------------------------- |
| `POST /api/context/pack`, MCP `context`, `sibyl context` | Graph and raw memory                     | A context pack in sections |
| `POST /api/search`, MCP `search`                         | Graph, raw memory, and crawled documents | A flat, ranked list        |

## What Is Searched

Sibyl keeps three kinds of searchable data in one SurrealDB database, which does the graph
traversal, the vector search, and the full-text search:

- **Graph memory.** Entities and the relationships between them.
- **Raw memory.** The original text of each capture and imported document. Entities refer back to
  the raw memories they came from.
- **Crawled documents.** Pages from [crawled sources](../guide/sources.md), split into chunks.

### Where It Is Stored

Every organization has its own SurrealDB namespace for its graph, named `org_<uuid_hex>`. Raw
memories, crawled documents, and accounts are in two namespaces that all organizations share.

```
SurrealDB
├── ns: org_a1b2c3d4...   ← organization A: entities, relationships
├── ns: org_e5f67890...   ← organization B: entities, relationships
├── ns: sibyl_content     ← raw memories and crawled documents, scoped by organization_id
└── ns: sibyl_auth        ← accounts and permissions, scoped by organization_id
```

If you change this code, keep these rules in mind:

- **A graph query cannot reach another organization's graph,** because the organization decides
  which namespace the query runs in. Every graph operation needs a `group_id`, the organization's
  ID, and there is no default.
- **The shared namespaces depend on filters.** Every query there must keep its `organization_id`
  condition, and the table permissions and API checks must stay in place.
- **Deleting an organization has two parts:** clear its graph namespace, and delete its rows from
  the shared namespaces.
- **Each organization has its own connection pool,** from `get_surreal_graph_client(group_id)`.
  Queries within one organization run concurrently. An embedded database is limited to one
  connection, because the embedded engine does not detect conflicting writes.

### What a Saved Memory Becomes

`POST /api/entities` stores the entity and the links it names, then queues what can be derived from
them and returns. The job reads the stored entity, so whichever job of two saves runs last, it works
from the text that was saved last. With `?sync=true`, or when the queue is unavailable, the server
does that work before it responds.

- **An `entity` record** holds the name, content, type, scope, and source, plus a `name_embedding`
  vector.
- **A `relates_to` record** holds a relationship's type and a sentence describing it, plus a
  `fact_embedding` vector.
- **`passage` entities** are added when the content is over 2,000 characters, so that one section of
  a long memory can match on its own. Content over 50,000 characters is rejected.
- **Small `topic`, `claim`, `event`, and `preference` entities** are derived from the text with
  fixed rules.
- **Entities found by a language model** are added by a background job if you turn on
  `SIBYL_AUTO_EXTRACT_ENTITIES`, which is off by default. Writes never wait for it, and retrieval
  does not depend on it.

## Collecting Candidates

### For a Context Pack

`context_search`, in
[`retrieval/search.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/retrieval/search.py),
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

The first seven run at the same time. Sibyl then drops what the reader may not see and what has been
superseded or retired, and only then expands the graph. The order matters: starting from a retired
or hidden memory would let it steer the answer through its neighbors.

Raw memories do not start an expansion, because relationships belong to entities. For the same
reason nothing supersedes a raw memory itself: it is dropped when every entry made from it has been
superseded for the reader. The facts, passages and names taken from a superseded entry are dropped
with it. Saving a title again also marks the text that the entry had before, if all of its readers
can read the new one, and recall leaves marked texts out before any limit applies. Facts and
passages name the raw memory they were taken from, so they leave with it, and a fact that the new
text states too is stored again.

Vector search uses an HNSW index, an approximate nearest-neighbor index, built with `efc=150` and
`m=12`. The query-time `ef` is at least 40 and rises with the number of candidates requested.

### For a Search

`/api/search` runs three searches and merges their results by position: graph, raw memory, and
crawled documents.

The graph part is `hybrid_search`, in
[`retrieval/hybrid.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/retrieval/hybrid.py).
It finds entities by vector and by words, then follows relationships up to two steps out from the
best of them. Each relationship type has its own weight, set in
[`models/relations.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/models/relations.py):
`DEPENDS_ON` counts for more than `RELATED_TO`, and `MENTIONS` for least.

## Merging and Scoring

### Merging by Position

Scores from different lookups cannot be compared directly, so Sibyl merges the lists with
**reciprocal rank fusion** (RRF): each list gives an item `1 / (60 + rank)` points, and the points
add up. An item near the top of several lists wins.

`SIBYL_FUSION_BACKEND` chooses where context packs do this: `python_rrf`, the default, or
`surreal_rrf`, which uses SurrealDB's `search::rrf()` and falls back to Python if that fails. The
Python version is in
[`retrieval/fusion.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/retrieval/fusion.py).

### Adjusting the Scores

A context pack then multiplies the merged scores:

| Condition                                                                                  | Effect            |
| ------------------------------------------------------------------------------------------ | ----------------- |
| Raw memory                                                                                 | × 1.4             |
| Matched an exact key                                                                       | × 1.4             |
| Task in `doing`, `in_progress`, or `review`                                                | × 1.3             |
| Belongs to the current project                                                             | × 1.2             |
| Found by graph expansion and by another signal                                             | Up to × 1.2       |
| Recent                                                                                     | Up to × 1.5       |
| Found only by graph expansion                                                              | × 0.45            |
| Found only by vector search, in one project, by a reader who can open more than 10 of them | Between 1 and 0.1 |

Older memories also lose score gradually, down to a floor of 10%. Memories that agents use and cite
fade more slowly, and memories reported as misleading fade faster.

`hybrid_search` applies the × 0.45 and the fading, and not the other rows. It also raises an item by
up to × 1.3 for containing the query's words. It can rerank with a cross-encoder model, which is off
by default (`SIBYL_RERANK_ENABLED`).

### Relative Dates in the Query

When the query says "yesterday", "today", "recently", "two weeks ago", or "last week", "last month",
or "last year", closeness to that date replaces the fading. A calendar date such as "March 3" is
matched as words only.

A context pack counts back from the current time. `/api/search` counts back from `reference_time`,
and ignores these phrases when the request does not send one.

## Ranking by Coverage

Both ways in finish with the same ranker, `rank_items_by_query_coverage` in
[`retrieval/query_ranking.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/retrieval/query_ranking.py).
It reorders the list by how well each candidate's text covers the query, using fixed rules. It then
runs a second time on its own output, and keeps that result only if the top of the list improves
without the top ten losing coverage.

The ranker does nothing when the query has fewer than two keywords, when there are fewer than two
candidates, or when no candidate's text matches the query at all.

### The Evidence It Weighs

Each candidate's final score is a weighted sum. The position it already held after merging carries
the most weight, so the ranker adjusts the order more often than it overturns it. The other parts
are:

- **Quoted text.** Whether the candidate contains a phrase the query put in quotes.
- **Keyword overlap.** How many of the query's words appear, with rare words counting more.
- **Best segment.** The strongest match within a short stretch of the text.
- **Phrases.** Query words that appear next to each other.
- **What the user said.** In a stored conversation, matches in the user's own messages.
- **What the assistant said.** Used when the query asks about it, as in "what did you recommend".
- **Personal statements.** Phrases such as "I recently", "I bought", or "my favorite".
- **Preferences.** Phrases such as "I prefer" or "I like", for queries that ask about preferences.
- **Dates.** How close the candidate is to a relative date in the query.
- **Question shape.** See the next section.

### Question Shapes

Some questions need more than similar text. "How many workshops did I attend" needs every workshop,
and five memories about the same one do not answer it. The ranker recognizes these shapes by their
wording:

| Shape               | Recognized by                                                        |
| ------------------- | -------------------------------------------------------------------- |
| Counting or listing | "how many", "how much", "total number", "order of"                   |
| Time                | "ago", "before", "after", "first", "last", "recently"                |
| Earlier answers     | "you said", "you recommended", "previous conversation"               |
| Things made         | "wrote", "generated", or "built", with a word for what was made      |
| Actions             | Buying, building, fixing, attending, presenting, volunteering, using |
| Brands              | Which brand of something is used                                     |
| Frequency           | How often something happens                                          |
| Recommendations     | A request for a suggestion, matched to stated preferences            |

These rules are handwritten, and they were developed by studying failures on the LongMemEval
benchmark. They match the wording of a question, never a benchmark case ID, and questions phrased in
other ways get no help from them. The benchmark calls the running API, so it measures this same
ranker.

### Protecting the Top Five

For most queries, the ranker sorts by the final score. For some shapes it is more careful. It starts
from the original top five, and lets a lower candidate in only when that candidate has clear
evidence. It must also beat an item in the top five by a set margin, or replace one with weak
evidence.

| Query                         | How the top five can change                                           |
| ----------------------------- | --------------------------------------------------------------------- |
| Preference                    | As above, and the first result is protected if its evidence is strong |
| Counting or listing           | Only items with weak evidence can be replaced                         |
| Something made                | As above, and items with strong evidence move to the front            |
| Time, with a relative date    | As above                                                              |
| Time, without one             | No item is replaced. The five can change order                        |
| Recommendation or stated fact | An item is replaced only by a close match to a fact the user stated   |

For any query with a quoted phrase, if no top-five result contains the whole phrase, the best
candidate that does replaces the lowest-scoring one.

## Building the Context Pack

`compile_context`, in
[`sibyl_core/tools/context.py`](https://github.com/hyperb1iss/sibyl/blob/main/packages/python/sibyl-core/src/sibyl_core/tools/context.py),
turns the ranked list into sections. It takes items from the sections in turn, so one busy section
cannot use the whole budget. A pack holds up to 24 items by default, 8 for the short pack an agent
gets when it starts, and at most 50.

- **Tasks in progress are looked up separately.** They join the pack when search also found them, or
  when they share enough words with the goal.
- **Two records of the same memory become one item,** for example a capture and the episode made
  from it.
- **A long memory gives way to its passages** only when the pack already holds all of them.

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

::: tip No language model does not mean no API calls

With a hosted provider, the embedding API is called when a memory is written and when a query is
embedded. Choose the `local` provider to avoid that for graph memory.

:::

## When Part of It Fails

A failed lookup costs results, not the whole answer:

- **The embedding provider fails or times out.** Sibyl continues with the text lookups and returns
  what they find.
- **One source of `/api/search` fails.** The others still answer. `filters.search_source_degraded`
  is `true` in the response, and `filters.search_source_failures` names the source.
- **Context retrieval itself fails.** The pack is built from the `/api/search` path instead.

## Seeing Why Something Ranked

| To see                                 | Use                                  |
| -------------------------------------- | ------------------------------------ |
| How each item in a context pack ranked | `sibyl context "..." --json --audit` |
| Server, queue, and embedding state     | `sibyl debug status`                 |
| Recent errors                          | `sibyl logs tail -l error`           |
| What is stored                         | `sibyl debug query "..."`            |

These log events point at retrieval problems. All of them are warnings, so list them with
`sibyl logs tail -l warning`:

- `surreal_query_failed`: a database query failed.
- `surreal_query_slow`: a query was slow but succeeded.
- `graph_embedding_failed` and `vector_embedding_failed`: the embedding provider failed or timed
  out.
- `context_native_search_failed`: a context pack was built from the fallback.

[Benchmark Methodology](../testing/benchmark-methodology.md) says how to test a change to any of
this, and [Storage](../deployment/storage.md) says why one database does all of it.
