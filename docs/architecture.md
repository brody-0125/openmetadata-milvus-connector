# Architecture

## Ownership

| Boundary | Modules | Responsibility |
| --- | --- | --- |
| Entry points | `cli`, `source`, `config` | Validate configuration, choose transport and translate outcomes to CLI exit codes or workflow errors. |
| Ports and errors | `contracts`, `errors`, `retry` | Describe clients, transport, creation records, metadata bundles, diagnostic codes and the read retry budget. |
| Milvus | `reader`, `discovery` | Open a dedicated client per worker and database, permit only named metadata reads and compare observations around each collection. |
| Schema | `model`, `continuity`, `projection` | Normalize source shapes, retain compatible optional data and map fields to OpenMetadata columns. |
| Catalog | `transport`, `catalog` | Authenticate HTTP sessions, page by database, register properties, plan creates and verify patches. The SDK adapter supplies the other transport. |
| Policy | `governance`, `reconciliation` | Apply explicit registry declarations, owned tags, upstream edges and deletion guards. |
| Execution | `engine`, `publication`, `report`, `state` | Manage a run, bound work in flight, defer ambiguous aliases, report results and checkpoint verified identities. |

## Execution order

~~~mermaid
flowchart TD
    A[Validate options] --> B[Lock journal and mark run RUNNING]
    B --> C[Check catalog types and service]
    C --> D[List databases and apply filters]
    D --> E[Read full collection name set]
    E --> F[Verify database and default schema]
    F --> G[Read prior catalog record and Milvus details]
    G --> H{Complete and consistent?}
    H -->|No| I[Record issue and hold table]
    H -->|Yes| J[Verify identity and alias claims]
    J --> K[Create or patch owned values]
    K --> L[Read back and verify lineage]
    L --> M[Checkpoint successful asset]
    I --> N[Close database readers]
    M --> N
    N --> O{All scopes complete?}
    O -->|Yes| P[Confirm alias events and evaluate deletion policy]
    O -->|No| Q[Reset absence counts]
    P --> R[Finish run and release lock]
    Q --> R
~~~

The coordinator is the only SQLite writer. A database has at most `maxWorkers` pending collection jobs per batch. Names, alias claims and deletion scopes scale with inventory size. Full collection definitions stay bounded by the batch. A new alias assignment is deferred until the database pass completes and is re-read before publication. A conflict or incomplete first pass holds the pending assignment.

The standalone CLI consumes `Create` records synchronously through `Catalog.create`. The OpenMetadata source converts those same records to generated request models and yields `Either(right=...)` to the synchronous sink. Resuming the iterator performs readback. Updates use a JSON Patch version test and target only the connector's properties, structural columns or enabled tag set. A no-change read reuses the verified entity. This is optimistic coordination across two systems. It cannot prevent all races with other writers.

## Data contract

`milvusDefinition` stores compact, sorted-key JSON with `format` 1. Collection and field IDs and raw source timestamps are decimal strings. Field declaration order and function input/output order are significant. Paths are arrays of components. A declared nested vector reported as `tiles[patch]` or `tiles.patch` maps to `["tiles","patch"]`. JSON index paths remain index parameters. The dynamic `$meta` marker does not create columns for inferred keys.

| Milvus field | Catalog column | Field metadata |
| --- | --- | --- |
| FLOAT_VECTOR, FLOAT16_VECTOR, BFLOAT16_VECTOR | ARRAY of FLOAT | Original vector type and dimension in elements |
| INT8_VECTOR | ARRAY of TINYINT | Dimension in elements |
| BINARY_VECTOR | VARBINARY | Dimension in bits and catalog data length in bytes |
| SPARSE_FLOAT_VECTOR | UNKNOWN | Explicit sparse type, dimension omitted |
| Array of structs | ARRAY of STRUCT with children | Parent capacity, child paths, repeated vector cardinality |
| Unrecognized type | UNKNOWN | Original enum name or numeric code and a warning |

`milvusVectors` is display text. `search` uses `milvusDefinition`, scopes tables to the configured service and instance, walks field paths and binds index and function references before applying predicates. It never queries the Milvus data plane. Display text or broad catalog keyword matching cannot prove a field-level conjunction.

## Exceptions and outcomes

- `ConfigurationError` rejects invalid settings before a governed action. `SourceError` classifies a named Milvus operation. `CatalogError` carries a catalog code. `StateError` represents lock, journal or identity problems.
- `InvalidMetadata` rejects invalid schema or source identity. `IncompleteMetadata` holds uncertain records. Optional detail failures also mark the `Bundle` partial. The whole affected table is held so a successful scope cannot overwrite a previously complete definition.
- Only transient metadata reads retry, with exponential backoff from 0.25 seconds capped at 3 seconds. `maxRetries` counts extra attempts. Connector writes are never replayed automatically. A changed schema, index set or alias has a separate collection consistency retry budget.
- A successful `sync` exits 0. A partial or failed report exits 1. Command configuration and uncaught boundary errors exit 2. A failed SDK run raises a workflow error. Reports contain bounded diagnostics (up to 100 issues), counters, hashes and times. They omit raw payloads and exception messages. Configure independent platform and proxy logging according to your deployment's data policy.

For databases with a known inventory, `discovered = excluded + succeeded + partial + failed`. Warnings are counted independently. An unreadable database appears in `unknownDatabases`. Estimated row counts, index progress and load state stay in the local journal and do not create catalog versions.

## Recovery

1. Inspect `status`, `issues`, `unknownDatabases`, `sourceRetries`, `catalogRetries`, `closeFailures` and `deletion.reason`. Distinguish a blocked scope from a source or catalog outage.
2. Keep the journal with its service and instance. A persisted `RUNNING` marker invalidates the prior deletion streak after a process exit. The file lock is local to one host. Use one writer per service and a persistent directory with restricted permissions. Back up SQLite only while idle or with SQLite's backup API.
3. After a lost response, rerun the same configuration. The connector compares current catalog identity and definitions before issuing new writes. A different table UUID, a different collection ID or a missing ownership definition requires operator review. There is no automatic claim of existing unmanaged tables.
4. For `CURATED_FIELD_CONFLICT`, preserve or migrate the affected annotations explicitly before resuming. For `REGISTRY_REBIND_REQUIRED`, inspect the new vector and either pin its reviewed `fieldId` or remove the declaration. A rename candidate keeps the earlier catalog table for review.
5. If database visibility shrinks, investigate roles and listing behavior. After a deliberate permanent scope change, use a reviewed new state path and visibility key to establish a new baseline. Never clear state as a shortcut to approve a delete.

## Alias ownership during interrupted writes

The coordinator reserves a new alias in SQLite before queuing a REST write or
yielding a record to the SDK sink. A lost acknowledgement, failed lineage write
or process exit keeps the reservation. It does not advance the asset checkpoint.
A transfer waits for verified removal on the former owner or a matching, approved
soft-delete tombstone. Include the old collection in a clean run to retire a stale
reservation. A filtered or missing owner alone cannot release it.

When collections exchange aliases, each can be waiting for the other to
release a name. A complete, unfiltered database pass rechecks the participants,
removes the outgoing claims from their catalog records and verifies each
removal before publishing the new assignments. Readers may briefly see an
unassigned alias. The transfer is not atomic across tables. If a write or its
readback fails, rerun the full sync with the same journal. The last complete
inventory remains the baseline for retarget events until the run succeeds.

With deletion enabled, recovery verifies the pending operation after service
validation and before publication. Recovery never repeats DELETE. A recovery run
cannot approve a second deletion, and a new absence streak must follow.
