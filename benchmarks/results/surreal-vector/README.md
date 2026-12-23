# Vector Index Benchmark

This benchmark compares SurrealDB's two vector indexes, HNSW and DiskANN, on searches like the ones
Sibyl runs over document chunks. Run it before you propose a change of index. Sibyl uses HNSW until
a saved result shows that DiskANN keeps the same recall, improves p95 latency on the target
workload, and does not take much longer to build.

No such result exists yet. The committed file, `diskann_decision_2026-05-30.json`, is a smoke run on
180 rows, on an embedded database that did not support DiskANN. It recommends `keep_hnsw` for that
reason, and says nothing about speed.

## Run It

A quick local run on an embedded database:

```bash
moon run vector-index-bench -- --rows 1000 --dimensions 128 --queries 20
```

The report is written to this directory. It records the SurrealDB version, the shape of the data,
the index definitions, the filters, recall, p50 and p95 latency, build time, and disk use.

For a result you can decide on, raise `--rows`, `--dimensions` and `--content-bytes` until the data
is larger than the memory of the target machine, and use `--url` to test a real server.
`--skip-diskann` measures HNSW alone.

The query filters on `organization_id` and `source_id` before the vector search, as production does.
If HNSW returns nothing, treat it as a problem with the query plan, not as evidence for DiskANN.
