# Validation record

This record separates the pre-refactor measurements from the post-refactor functional checks. [Machine-readable results](measurements.json) give the two tested wheel digests, per-round timings, call counts and resource observations. A wheel rebuilt from source may have different ZIP timestamps.

## Environments

Both profiles ran in local Docker against the same OpenMetadata 2.0.5 catalog, with ingestion 2.0.5.1 and PyMilvus 2.6.19. E3 used standalone Milvus 2.6.17 and ran first. E1 used standalone Milvus 2.5.27. The initial OpenMetadata target [1.12.0-release was withdrawn](https://github.com/open-metadata/OpenMetadata/releases/tag/1.12.0-release). That version, distributed Milvus, managed services and live mutual TLS were outside the tested matrix.

## Final functional checks

The following checks used the refactored connector, including a fix for protobuf repeated scalar containers in BM25 endpoints. The CLI ran from the installed wheel. The ingestion worker imported the same wheel contents.

| Check | E3 | E1 |
| --- | --- | --- |
| CLI check, bootstrap, sync twice, compare IDs, versions and definitions | Passed | Passed |
| CLI 384/COSINE/HNSW match, 384/IP rejection, BM25 lookup | Passed | Passed |
| SDK example YAML with includes only, synchronous sink, journal and service-scoped catalog scan | 2 selected, 2 excluded | 2 selected, 2 excluded |
| Repeat SDK ingestion after adding description, owner and tag | Snapshot unchanged | Snapshot unchanged |
| Token and username/password access to temporary authenticated fixtures | Passed | Passed |
| Additional collection schemas published and re-read twice | 11 of 11 exposed | 9 of 9 exposed |
| Explicit tag, upstream lineage and repeat check | Passed | Passed |
| Add a field while retaining the table ID | Passed | Outside this fixture |
| Nested `tiles[patch]` vector index, HNSW and MAX_SIM_COSINE | Correct `["tiles","patch"]` binding | Struct omitted by server |

Both servers rejected the nullable-vector fixture. E1 also rejected the INT8 vector and timestamp-with-time-zone fixtures. E1 accepted a collection with a struct request but returned no struct field. Its nine records cover only the visible definitions. Unavailable server capabilities do not count as successful feature checks.

The offline run passed 215 tests. The eight tests requiring the optional ingestion SDK passed separately in the official ingestion image. Ruff checked sources, tests and examples. To repeat the functional path, load the small [LoomAtlas](https://github.com/brody-0125/loomatlas) fixture, run the commands in [the README](../README.md), capture catalog IDs and versions, add a manual annotation, then repeat `sync`. The public examples expect `loom_20000` and `loom_20000_text`. The lab also held the large fixture pair outside that filter.

## Earlier baseline measurements

### Inventory size

Each trial used a fresh catalog service, four workers, identity verification, no statistics and no induced network fault. Each empty Milvus collection had an INT64 primary key, VARCHAR label and 128-dimensional FLOAT_VECTOR. The table counts measure inventory scale separately from the number of data rows in LoomAtlas.

| Collections | E3 elapsed seconds | E1 elapsed seconds | Catalog calls per trial |
| ---: | ---: | ---: | ---: |
| 100 | 5.015, 4.235, 4.188 | 6.281, 4.703, 5.094 | 310 |
| 1,000 | 39.610 | 54.969 | 3,010 |
| 10,000 | 397.875 | 616.829 | 30,010 |

The ingestion timers exclude separate fixture preparation and the independent catalog audit. All names, distinct table IDs and expected shapes were checked after every trial. Source and catalog retry counters were zero. The peak connector process RSS in the 10,000-collection trials was 109,748,224 bytes on E3 and 109,912,064 bytes on E1. These are local observations. One trial at each larger size gives no tail-latency estimate.

### Fault injection and recovery

For each profile the SDK ingested the small 20,000-row pair through separate Toxiproxy routes to Milvus and OpenMetadata. Three rounds produced 45 outcomes per profile. Each round covered a baseline, latency with jitter, a 900 ms timeout and a disabled route on each side. After each timeout or disabled route, the proxy was restored and two clean runs were checked. All 12 expected failures were observed and all 24 recovery runs succeeded per profile. The remaining nine baseline and latency cases succeeded. On E1 one catalog timeout took 21.449 seconds during SDK client initialization.

Twenty additional recovery steps per profile covered interrupted writes, lost responses, alias retargeting, restart, concurrent invocation, identity change and explicit catalog-only deletion of one isolated synthetic table. The test used dedicated fixtures. Never perform fault injection on a shared production route.

### Repeated ingestion

The same worker process ran every five minutes against the one-million-row collection and the companion 20,000-row text collection for four hours per profile. No rows were read by the connector.

| Observation | E3 | E1 |
| --- | ---: | ---: |
| Successful runs | 48/48 | 48/48 |
| Missed or overlapping runs | 0 | 0 |
| First to last idle RSS change | +3.42 MiB | +3.52 MiB |
| Idle file descriptors | 4 | 4 |
| Idle TCP connections at exit | 0 | 0 |
| Fresh-process recovery including imports | 9.113 s | 8.718 s |

A fresh process using the saved checkpoint reached the same catalog snapshot in each environment. A four-hour observation cannot establish an indefinite memory bound.

### Findings and limits

- The initial E3 schema run held the nested vector table because the index endpoint used bracket notation. The final functional run verified that binding and the unchanged repeat.
- During E1 fixture creation, etcd timed out. Preparation resumed and the full inventory was checked before timing began. Two intentionally stopped 2.5.27 containers logged a context-cancelled panic after SIGTERM and exited with code 134. Docker did not report an OOM kill. The data-bearing instance restarted and the full ID and alias audit matched.
- The refactor changed the reader, publication flow, error handling and deletion guards. The timing, four-hour runs and injected network faults above apply to the earlier build. Only functional checks were repeated after refactoring.
