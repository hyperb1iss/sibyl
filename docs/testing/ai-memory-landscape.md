---
title: AI Memory Landscape
description:
  How Sibyl compares with other AI memory systems, and which published scores can be compared
---

# AI Memory Landscape

This page compares Sibyl with other AI memory systems. Sibyl does not currently publish a citable
LongMemEval-S number, because the result from before 1.0 was withdrawn (see
[LongMemEval-S](./longmemeval.md)). The page therefore compares methods and architecture instead of
ranking scores.

The survey of other systems dates from June 2026. Scores and products change quickly, so check the
linked source before you rely on a number.

## The Apples-and-Oranges Problem

"LongMemEval score" can mean two different numbers, depending on what the publisher measured. Many
public comparison tables mix them.

**Retrieval recall (what Sibyl's harness reports).** Did the search return the past sessions that
contain the answer? It is measured as `Recall@K` and `NDCG@K` against the `answer_session_ids` in
the dataset. No model writes an answer, and no LLM judges one.

**End-to-end QA accuracy (a different measurement).** Did the full system answer the question
correctly? The system retrieves sessions, a reader model writes an answer, and an LLM judge grades
it with the per-question rubric from the
[original LongMemEval paper](https://arxiv.org/abs/2410.10813). One percentage covers retrieval,
reading, writing, and judging.

Finding the right sessions is necessary for a correct answer but does not guarantee one, so a
retrieval score is usually higher than a QA score on the same data. The
[agentmemory benchmark notes](https://github.com/rohitg00/agentmemory/blob/main/benchmark/LONGMEMEVAL.md)
and [MemPalace issue #875](https://github.com/MemPalace/mempalace/issues/875) both warn against
comparing the two.

There is a second distinction inside retrieval:

- **`recall_any@K`** (also called "hit@K"): did _any_ correct session appear in the top K?
- **`recall_all@K`**: did _every_ correct session appear in the top K? This matters because 324 of
  the 500 LongMemEval-S questions have more than one correct session: 250 have two, 41 have three,
  and 33 have four to six.

Sibyl's harness reports `hit@k`, which is the same as `recall_any@k`, and strict `recall@k`, which
is the fraction of the correct sessions that appeared in the top K. When MemPalace and agentmemory
report "R@5", they mean `recall_any@5`.

## Where Sibyl Sits

Sibyl combines six properties. Among the systems below, we found none that has all six.

| Property                                                       | Sibyl | Notes                                                        |
| -------------------------------------------------------------- | :---: | ------------------------------------------------------------ |
| Self-hosted, open source                                       |   ✓   | Apache-2.0. No mandatory cloud.                              |
| Graph-native runtime (graph + vector + full-text + traversal)  |   ✓   | All in SurrealDB.                                            |
| Physical tenant isolation (one namespace per organization)     |   ✓   | Separate SurrealDB namespaces, not a filter on shared data.  |
| Source-preserving memory records                               |   ✓   | Session entities keep their original content.                |
| Benchmarks on the live API with reproducible CI artifacts      |   ✓   | The full eval searches through `POST /api/search`.           |
| No LLM in the retrieval or extraction path (for the benchmark) |   ✓   | OpenAI embeddings used; no LLM extraction, no LLM reranking. |

How other systems compare on those six:

- [**Cognee**](https://www.cognee.ai/) comes closest. It is self-hosted and graph-native. Its
  [multi-user mode](https://docs.cognee.ai/core-concepts/multi-user-mode/multi-user-mode-overview)
  gives each dataset its own graph and vector store when the storage backend supports it. It
  extracts memories with an LLM.
- [**Graphiti**](https://github.com/getzep/graphiti), the open-source engine behind Zep, is the
  closest in architecture. It is a library: you bring the database, the multi-tenancy, and an LLM
  for extraction. Zep itself
  [stopped maintaining its self-hosted Community Edition](https://blog.getzep.com/announcing-a-new-direction-for-zeps-open-source-strategy/)
  in April 2025.
- [**Memweave**](https://github.com/sachinsharma9780/memweave) is self-hosted, preserves sources,
  and retrieves without an LLM. It is a single-process library over files on disk, without a graph
  or multiple tenants.
- [**Mastra**](https://mastra.ai/) Observational Memory is self-hosted. It uses two LLMs, an
  Observer and a Reflector, to compress conversations into observations, so it does not aim to
  preserve sources.
- [**Mem0**](https://mem0.ai/) benchmarks its hosted product. It is vector-first with entity
  linking, and it extracts memories with an LLM by default.
- [**Letta**](https://www.letta.com/) is self-hosted, but it is a runtime for stateful agents and
  not a separate memory service. We found no published LongMemEval numbers for it.

None of the six properties is unique to Sibyl.

## Retrieval-Axis Comparison (Sibyl's Lane)

These systems publish retrieval numbers on LongMemEval-S.

| System           | Headline                        | Metric type  | Strict multi-answer | LLM in retrieval | Live API | Tenant isolation |
| ---------------- | ------------------------------- | ------------ | :-----------------: | :--------------: | :------: | :--------------: |
| **Sibyl**        | none citable (withdrawn)        | strict R@K   |          ✓          |        ✗         |    ✓     |        ✓         |
| MemPalace raw    | 96.6% R@5                       | recall_any@K |          ✗          |        ✗         |    ✗     |        ✗         |
| MemPalace hybrid | 100% R@5 (full), 98.4% held-out | recall_any@K |          ✗          |   yes (Haiku)    |    ✗     |        ✗         |
| Memweave         | 98.0% R@5, 99.11% R@10          | recall_any@K |       unclear       |        ✗         |    ✗     |    filesystem    |
| agentmemory      | 95.2% R@5, 98.6% R@10           | recall_any@K |          ✗          |        ✗         |    ✗     |        ✗         |

[**Memweave**](https://github.com/sachinsharma9780/memweave) has the best-documented number here.
Its 98.0% R@5 and 99.11% R@10 come from one split of 450 held-out questions, with 50 others used for
tuning. Repeated over five such splits, its mean R@5 is 97.24% with a standard deviation of 0.12
points. Its README defines recall as the correct session appearing in the top K, which is closer to
`recall_any` than to strict recall. Memweave keeps memories in plain Markdown files with a SQLite
index and needs no server, which makes it a good choice for a single developer on a laptop.

[**MemPalace**](https://github.com/MemPalace/mempalace) needs more care. The 96.6% raw number is
[a ChromaDB and `all-MiniLM-L6-v2` baseline](https://github.com/MemPalace/mempalace/issues/214) that
does not use the project's "palace" features. Turning those features on _reduces_ recall, to 89.4%
with rooms and 84.2% with AAAK compression. The 100% hybrid result was reached by fixing the
questions that failed and testing on the same set again
([Hindsight's critique](https://hindsight.ai/articles/mempalace-benchmarks),
[MemPalace #875](https://github.com/MemPalace/mempalace/issues/875)). The number to use is the 98.4%
held-out result, which is `recall_any@5` measured offline.

[**agentmemory**](https://github.com/rohitg00/agentmemory) is a small and clear reference point. It
combines BM25 keyword search with `all-MiniLM-L6-v2` vectors, uses no LLM, and states the metric and
its limits next to the results.

## QA-Accuracy Comparison (Different Lane)

These systems report end-to-end QA accuracy on LongMemEval with an LLM judge. Sibyl does not
currently publish a citable number for this measurement. The table is here to show that these are
different numbers from the ones above. Every score is reported by the vendor, and the reader and
judge models differ, so the rows are not directly comparable with each other either.

| System                                                                                                                                                      |   Headline | Reader model    | Judge          | LLM extraction | LLM reranker |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------: | --------------- | -------------- | :------------: | :----------: |
| [OMEGA](https://dev.to/singularityjason/how-i-built-a-memory-system-that-scores-954-on-longmemeval-1-on-the-leaderboard-2md3)                               |      95.4% | GPT-4.1         | likely GPT-4o  |     likely     |      ✓       |
| [Mastra OM](https://mastra.ai/research/observational-memory)                                                                                                |     94.87% | GPT-5-mini      | GPT-4o         |       ✓        |  not stated  |
| [Mem0 (Apr 2026)](https://mem0.ai/blog/mem0-the-token-efficient-memory-algorithm)                                                                           |      94.4% | (managed)       | GPT-4o         |       ✓        |      ✓       |
| [ByteRover](https://arxiv.org/abs/2604.01599)                                                                                                               |      92.8% | Gemini 3.1 Pro  | Gemini 3 Flash |       ✓        |  not stated  |
| [Hindsight](https://arxiv.org/abs/2512.12818)                                                                                                               |      91.4% | Gemini 3 Pro    | GPT-OSS-120B   |       ✓        |      ✓       |
| [Memoria (MatrixOrigin)](https://dev.to/origin_matrix_b790e656217/benchmarking-memoria-on-longmemeval-strong-memory-retrieval-clear-reader-separation-435b) |     88.78% | Claude Opus 4.6 | GPT-5.4        |   not stated   |  not stated  |
| [Emergence AI](https://www.emergence.ai/blog/sota-on-longmemeval-with-rag)                                                                                  |        86% | GPT-4o          | GPT-4o         |       ✓        |      ✓       |
| Supermemory                                                                                                                                                 | 81.6-85.4% | various         | GPT-4o         |       ✓        |   unknown    |
| [RetainDB](https://www.retaindb.com/benchmark)                                                                                                              |        79% | GPT-5.4         | GPT-5.4-mini   |       ✓        |      ✗       |
| [Zep (Cloud)](https://arxiv.org/abs/2501.13956)                                                                                                             |      71.2% | GPT-4o          | GPT-4o         |       ✓        |  not stated  |

Some rows need a note:

- OMEGA's 95.4% is the average of its per-category scores. Its raw score is 466 of 500 (93.2%).
- Memoria tested three readers. With GPT-5.4 as the reader, the score was 84.97%.
- Emergence AI's 86% is for an internal configuration that is not public.
- RetainDB used the smaller "oracle" version of the dataset, which contains only the sessions needed
  for the answer. It is not a LongMemEval-S result.

The two measurements answer different questions:

- Retrieval R@K answers: "did we find the right context?"
- QA accuracy answers: "did the whole pipeline produce an answer that the judge accepted?"

Both matter. Sibyl supplies the retrieval, and the reader model and prompt on top of it also
determine QA accuracy. Sibyl has a LongMemEval-S QA test with a `gpt-4o` reader, a `gpt-5.2` judge,
and fixed prompts, but its results can be compared only after a pinned run is published. See the
[QA-accuracy section](./longmemeval.md#qa-accuracy-lane) for the setup.

## The Architectural Landscape

Seven rough groups cover most of the field.

### Cluster 1: Hosted-First Commercial Platforms

[Mem0](https://mem0.ai/) (cloud, with a self-hosted open-source version),
[Zep Cloud](https://www.getzep.com/), and
[AWS AgentCore Memory](https://aws.amazon.com/bedrock/agentcore/). They use vector or hybrid search
and are built around a hosted service. Mem0
[removed external graph stores from its open-source version](https://docs.mem0.ai/migration/oss-v2-to-v3)
and offers graph memory only on its platform.

### Cluster 2: Self-Hostable Graph-Native Engines

[Cognee](https://www.cognee.ai/), [MemOS (MemTensor)](https://github.com/MemTensor/MemOS), and
[Graphiti](https://github.com/getzep/graphiti) as a library. These are the closest to Sibyl in
architecture. Cognee's store per dataset is the nearest equivalent to Sibyl's namespace per
organization.

### Cluster 3: Agent Runtimes That Bundle Memory

[Letta](https://www.letta.com/) (formerly MemGPT), [Mastra](https://mastra.ai/), and
[Agno](https://github.com/agno-agi/agno) (formerly Phidata). These are platforms for building
stateful agents, and memory is one part of them. Mastra's
[Observational Memory](https://mastra.ai/research/observational-memory) is the only one of the three
for which we found a LongMemEval QA score above 94%.

### Cluster 4: Framework-Coupled Memory Libraries

[LangMem](https://github.com/langchain-ai/langmem) (LangGraph), CrewAI memory, and third-party
add-ons for Pydantic AI. They are easy to add if you already use the framework. Microsoft has
[archived AutoGen](https://github.com/microsoft/autogen) and points its users to the
[Microsoft Agent Framework](https://learn.microsoft.com/en-us/agent-framework/migration-guide/from-autogen/).

### Cluster 5: Source-Preserving Local Libraries

[Memweave](https://github.com/sachinsharma9780/memweave) and
[MemPalace](https://github.com/MemPalace/mempalace). Both keep the original text as the source of
truth and run without a separate database server. The
[retrieval comparison](#retrieval-axis-comparison-sibyl-s-lane) above covers how far their benchmark
numbers can be trusted.

### Cluster 6: Provider-Bundled Consumer Memory

[Claude memory](https://claude.com/blog/claude-managed-agents-memory), including the file-based
memory for Managed Agents that entered public beta in April 2026, and
[ChatGPT memory](https://openai.com/index/memory-and-new-controls-for-chatgpt/). They do not compete
directly with a self-hosted memory system for developers, but they shape what users expect. As the
context windows of these models grow, fewer problems need a separate memory system.

### Cluster 7: Research Frontier

[Memory-R1](https://arxiv.org/abs/2508.19828), [A-MEM](https://arxiv.org/abs/2502.12110),
[Mem-α](https://arxiv.org/abs/2509.25911), [MAGMA](https://arxiv.org/abs/2601.03236),
[Kumiho](https://arxiv.org/abs/2603.17244), [FiFA](https://arxiv.org/html/2512.12856v1), and
[MemOS](https://arxiv.org/abs/2507.03724). These are research systems and benchmarks. Several of
them train the agent with reinforcement learning to decide what to store, change, and delete.

## Academic Frontier: Where Sibyl Trails

LongMemEval-S retrieval scores are crowded near the top of the scale, and research has moved on to
other problems. Sibyl trails the published work in these areas:

- **Cross-encoder reranker.** A cross-encoder is a model that scores each result against the query.
  [BGE-reranker-v2-m3](https://huggingface.co/BAAI/bge-reranker-v2-m3) and ColBERT are reported to
  add another +33-40% accuracy at 50-100 ms latency cost on most public benchmarks. Sibyl has an
  optional local cross-encoder for `/api/search`. It is off by default, and we have published no
  measurement with it on. The default ranking uses rules that are easier to inspect and cost less
  per query, but it is weaker on questions whose evidence is spread out, such as preferences.
- **Principled forgetting and consolidation.** [FadeMem](https://arxiv.org/abs/2601.18642) reports
  45% less storage with exponential decay of old memories.
  [FiFA](https://arxiv.org/html/2512.12856v1) compares six forgetting policies and includes privacy
  sensitivity. Sibyl has one policy: a scheduled job archives old, low-importance memories that
  Sibyl derived itself. Archived memories stay available through `include_archived`. This policy has
  not been benchmarked against FadeMem or FiFA.
- **Procedural memory and skill learning.**
  [Letta's skill learning](https://www.letta.com/blog/skill-learning) reports a relative gain of
  36.8% on Terminal-Bench 2.0. Sibyl stores procedures, which are step-by-step workflows, and can
  derive one from the learnings of a completed task. We have not measured whether they make agents
  better at later tasks.
- **Multi-graph disentanglement.** [MAGMA](https://arxiv.org/abs/2601.03236) splits memory into four
  graphs (semantic, temporal, causal, entity) and routes each query by intent. On LoCoMo its judge
  score is up to 45.5% higher than the baselines, the largest gap being against full context. On
  LongMemEval it uses 0.7-4.2k tokens per query, compared with 101k for full context. Sibyl uses a
  single graph.
- **RL-learned memory operations.** [Memory-R1](https://arxiv.org/abs/2508.19828) uses reinforcement
  learning on 152 question-answer pairs to teach a model when to add, update, or delete a memory,
  gaining 31% F1 / 49% BLEU / 36% LLM-judge over Mem0. Sibyl uses hand-written rules.
- **Belief revision semantics.** [Kumiho](https://arxiv.org/abs/2603.17244) proves that its graph
  memory follows formal rules for revising beliefs. Sibyl records that one memory supersedes or
  contradicts another and leaves superseded memories out of normal retrieval, without such a proof.
- **LongMemEval-V2.** This [benchmark for web agents](https://arxiv.org/abs/2605.12493) (May 2026,
  451 questions, up to 115M tokens of history) tests knowledge of workflows, of an environment's
  quirks, and of false premises. The best system in the paper, AgentRunbook-C, scores 72.5%. Sibyl
  has no published number.
- **BEAM (10M-token long-memory).** [Hindsight](https://hindsight.ai/oss/blog/2026/04/02/beam-sota)
  reports 64.1% at 10M tokens, 58% above the next published result it lists. Sibyl has not been
  evaluated at this scale.

## Honest Gaps

What Sibyl does not have:

1. **No citable LongMemEval-S retrieval number.** A new number needs a live full run on a current
   release that passes the benchmark gate.
2. **No published QA-accuracy number.** The test exists, but no pinned run has been published.
3. **No public local-embedding variant.** The full live eval uses OpenAI embeddings. A full run with
   `all-MiniLM-L6-v2` or BGE-M3 would be closer to what MemPalace raw and agentmemory measure.
4. **No published LongMemEval-V2 number.** The release experiment is blocked at its first stage (see
   [LongMemEval-V2](./longmemeval-v2.md)). Do not cite a score until a pinned receipt exists.
5. **No LoCoMo, BEAM, or FiFA numbers.** LongMemEval-S is one dataset, and it does not cover what
   the others test.
6. **No published latency and cost comparison.** Live runs record search latency, but we have not
   compared it with what other systems report.
7. **No reranker in the default ranking.** The optional cross-encoder is off by default and has no
   published measurement.
8. **Forgetting is basic.** One archiving policy exists and has not been tuned or benchmarked.
   Search and context ranking also lower the score of older memories, except when the query names a
   time.

## How To Read This Page

Retrieval R@K and end-to-end QA accuracy are different measurements, and many LongMemEval tables mix
them. Sibyl's harness measures retrieval. The numbers from Mem0, Mastra, OMEGA, Hindsight, Zep,
ByteRover, RetainDB, Supermemory, Memoria, and Emergence AI are QA-accuracy numbers.

Sibyl can currently defend its method but has no score to cite. The harness measures strict recall
as well as hit rate, runs through the live API, gives each question its own organization, and uses
no LLM in the retrieval or extraction path. The published retrieval numbers from MemPalace (98.4%
held-out), Memweave (98.0% held-out), and agentmemory (95.2%) use a more lenient metric and were
measured offline in a single-tenant setup.

If you have a primary source that contradicts something on this page, please open an issue.

## Related

- [LongMemEval-S](./longmemeval.md): how the eval runs, its method, and what a result may claim
- [Benchmark Methodology](./benchmark-methodology.md): the eval commands, gates, and reporting rules
- [Retrieval System Architecture](../architecture/retrieval-system.md): how Sibyl's retrieval path
  works
