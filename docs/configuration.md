# Configuration

## Local development

Copy [the CLI example](../examples/connector.yaml) to an ignored directory and point it at your own endpoints. This minimal configuration assumes an isolated, loopback-only Milvus without authentication. The catalog still requires `OM_JWT`. The URLs here use the products' common local ports. Use the mapped ports of your containers.

~~~yaml
connector:
  service: textile_vectors
  instance: textile_dev_01
  uri: http://127.0.0.1:19530
  secure: false
  authType: none
  statePath: ./local/checkpoints.sqlite
  tableFilterPattern:
    includes: ['^loom_20000(_text)?$']
catalog:
  url: http://127.0.0.1:8585/api/v1
  secure: false
~~~

Run from the same working directory each time or use an absolute state path. Set up [LoomAtlas](https://github.com/brody-0125/loomatlas) separately to obtain example collections. The loader writes to a development Milvus. This connector never seeds data. An empty match reports `SKIPPED_EMPTY_OR_FILTERED` during `check`.

## Identity, transport and access

| Connector option | Default | Meaning |
| --- | --- | --- |
| `uri` | required | Milvus HTTP(S) origin. Supply no credentials, path, query or fragment. |
| `service` | required | Dedicated OpenMetadata CustomDatabase service. The SDK reads `serviceName`. Dotted service names are quoted in FQNs. |
| `instance` | required | Stable logical instance identifier, up to 128 letters, digits, dots, underscores or hyphens. Keep it fixed across endpoint changes. |
| `statePath` | required | Persistent local SQLite path per writer. The parent directory must allow a lock file. |
| `secure` | true | Require HTTPS. Setting false permits HTTP. HTTPS connections still use TLS. |
| `authType` | token | `token` uses `MILVUS_TOKEN`. `password` uses `MILVUS_USER` and `MILVUS_PASSWORD`. `none` passes no credentials. |
| `serverName`, `caPemPath` | unset | HTTPS uses system trust by default. Supply a CA PEM for private trust, passed as PyMilvus `server_pem_path` in one-way TLS. Use the certificate's DNS name for the optional server name. |
| `clientPemPath`, `clientKeyPath` | unset | Mutual TLS requires both client files and `caPemPath`. The SDK receives the three mTLS arguments together. Mount PEMs read-only in the worker and keep their contents out of YAML and logs. |
| `databaseName` | default | Initial database, also needed when all databases are requested. |
| `includeAllDatabases` | false | List databases and create clients bound to individual databases. |
| `databaseFilterPattern`, `schemaFilterPattern`, `tableFilterPattern` | unset | Each accepts `includes` and `excludes` lists of Python regexes. Excludes win. The only schema name is `default`. |
| `useFqnForFiltering` | false | Apply regexes to fully qualified names. A table FQN follows `service.database.default.collection`. |

CLI catalog options are `url` ending in `/api/v1`, `secure` (true by default), and optional `ca` naming a trusted CA file. Supply `OM_JWT` through the environment. No secret values belong in the YAML, command arguments, state file or repository. Use an isolated account permitted to list and describe only the intended metadata. Optional operations require the corresponding read privileges. Do not reuse an instance identifier for another cluster.

## Collection policy

| Options | Default | Behavior |
| --- | --- | --- |
| `includeIndexes`, `includeScalarIndexes`, `includeJsonIndexes` | true | Collect vector indexes and optionally scalar and JSON indexes. Store an allowlist of parameters. |
| `includeFunctions`, `includeAliases` | true | Resolve function names and IDs. Verify alias targets. Unresolved functions do not establish field dependencies. |
| `includePartitions`, `includePartitionDetails` | true, false | Retain an exposed partition count. List names only with both settings enabled. |
| `maxPartitionsPerCollection` | 1000 | Sort and cap partition names. Preserve total, collected and omitted counts. Zero keeps counts only. |
| `includeAnalyzerParams` | true | Retain selected analyzer settings and language mappings. |
| `includeDescriptions`, `includeDefaultValues` | false | Opt in to selected descriptions and scalar defaults. Review the source for sensitive content first. Text screening cannot identify every secret. |
| `includeStatistics`, `includeLoadState` | false | Store volatile observations locally. Row count is an estimate. A missing value remains unknown. |
| `verifyCollectionIdentity` | true | Describe a second time and compare structural hashes. Required for deletion. |
| `maxConsistencyRetries` | 1 | Restart an inconsistent collection read once, or set to 0 to fail immediately. |
| `maxDefinitionBytes` | 262144 | UTF-8 limit for the JSON definition, minimum 256. Omit partition names first. Hold a table if required details still exceed the limit. |
| `timeout`, `maxRetries` | 30, 3 | Per-call seconds (1–300) and extra transient read attempts (0–5). A whole workflow has no single deadline here. |
| `maxWorkers` | 4 | CLI workers per database, 1–16. SDK publication is serial. |

An explicitly disabled optional scope can preserve earlier catalog values for unchanged field identities. Disabled does not erase a previously published description or default. Review older values separately if your data policy changes.

## Registry, tags and lineage

`registryPath` points to a UTF-8 JSON object keyed by table FQN. See [registry.json](../examples/registry.json). Each entry contains an ordered `path` and a `model` or `upstream` table FQN. Optional keys are `provider`, `version`, positive `dimension`, decimal string `fieldId` and `pipeline` (an existing pipeline FQN paired with `upstream`). A registry is an explicit local declaration. Model, dimension or path conflicts produce a warning. Pin `fieldId` when reassigning a path to a newly created field.

`enableAutomaticVectorTags` defaults to false. Pre-create the `MilvusVector` classification and matching tags such as `MilvusVector.FLOAT_VECTOR` before enabling it. Only automated tags in that namespace are recomputed. Manual labels survive.

`enableLineage` defaults to false and requires a registry. The connector resolves and verifies declared table-level upstream edges. It does not infer a pipeline from an embedding name. It does not remove previous edges or overwrite conflicting pipeline assignments.

## OpenMetadata workflow

The factory accepts a generated workflow source model or its Python or JSON dictionary.
It requires `serviceConnection.config.type: CustomDatabase`,
`sourcePythonClass: om_milvus.source.MilvusSource` in that connection
and `sourceConfig.config.type: DatabaseMetadata`. Missing or conflicting inner values fail before I/O. A dispatcher
may omit the outer source `type` after routing. When present it must be
`customDatabase` (case insensitive). The stored service is checked separately.

Set `includeTables: true` and `includeCustomProperties: true` in the DatabaseMetadata pipeline.
Both are required for collection identity, schema publication and readback. The generated ingestion
models default custom properties to false. Update existing workflows before upgrading. The source
rejects missing custom property consent and disabled required scopes before source or catalog I/O.
`includeTags: false` suppresses automatic vector tags on create and update without removing existing labels.

Bootstrap is separate from managed workflow setup. The CLI registers a CustomDatabase service with
the source class alone. Configure the connection options separately in the worker or managed service.
Both bootstrap and ingestion must be able to read the expected source class on the service.
A masked or conflicting binding blocks writes.

1. Use a worker with the matching OpenMetadata ingestion SDK and this connector. Installed-wheel CI tests ingestion SDK versions **2.0.5.1** and **2.1.2.0**. The [validation notes](validation.md) list the separate local OpenMetadata and Milvus server combinations. Keep the platform's dependency constraints in effect.
2. Run CLI `init` once for the same service, with permission to register custom properties on the database and table entity types and create the service. Existing incompatible types block registration. Grant the runtime account read access to those types and service plus the catalog read/write access needed for its scope.
3. Edit a local copy of [workflow.yaml](../examples/workflow.yaml). The SDK `hostPort` ends at `/api`. Keep `connectionOptions` values as strings. Set each filter once, preferably under `sourceConfig.config`. The example runner and CLI reject duplicate explicit YAML keys with `DUPLICATE_CONFIGURATION_KEY`. An explicit value can still override a default inherited through a YAML merge. The CLI reads the same options in native YAML types.
4. Mount the same durable state file for successive runs. Supply Milvus credentials and the catalog JWT in the worker. Run `python examples/run_workflow.py local/workflow.yaml`.
5. Keep `enable_async_pipeline` false and `bulk_sink_batch_size` 1. A yielded create must be visible when the source resumes. Leave `markDeletedTables`, `markDeletedSchemas`, `markDeletedDatabases` and `overrideMetadata` false. The adapter rejects unsafe overrides.

The CLI owns HTTP sessions. In SDK mode the workflow owns its authenticated catalog client and the sink. SDK initialization and sink behavior have separate transport and timeout policies. For its own requests the adapter calls the SDK client's private `_request` method with a per-call timeout, raw response handling and SDK retries disabled. CI exercises the transport contract with each tested SDK version. Run those tests before using a different version; this private method is not a compatibility guarantee.

If an OpenMetadata catalog read returns HTTP 503 with a positive `Retry-After` delay or a future HTTP date, the connector reports `HTTP_503` and defers the read to a later run. It does not sleep for the server's delay or schedule that run. An absent, empty, unparseable, zero or expired value leaves the normal `maxRetries` budget in effect. This does not change HTTP 429 handling or enable retries for writes.

For workflow filters the connector delegates to the installed SDK helpers for databases, schemas
and tables. They match from the start of a name, ignoring case. Excludes win. Use a leading `.*`
for substring matches. Keep `useFqnForFiltering` in the pipeline. A conflicting value in connection
options is rejected, including a conflict with the SDK's generated default. Standalone CLI filters
retain their case-sensitive Python `re.search` behavior. Use explicit anchors and case flags if you
need the same results in both modes.

## Resource limits

The CLI reads at most 1 MiB of YAML. Registry input is limited to 4 MiB of UTF-8 JSON, 10,000 table keys
and 10,000 declarations in total. Oversized inputs fail before ingestion. Search returns at most
1,000 matches by default. Use `--limit` (1 to 10,000) and continue with `--offset` equal to
`nextOffset` until that field is null. Keep the catalog stable while paging.
Search reports `UNSTABLE_SEARCH_PAGE` if a table ID repeats in the portion it scans
(fully qualified name is used when no ID is supplied). It returns no matches or
continuation on that error; retry against a stable catalog from the first window.
Each invocation uses a disposable local index of scanned identities in the system
temporary directory. It does not materialize all tables, compare different CLI
invocations, or guarantee a catalog snapshot.

Full multi-database runs compare the visible database names, including empty databases,
against a confirmed inventory for the same service ID, endpoint, instance, authentication
mode and visibility key. A missing database marks the run incomplete even when deletion is off.
Check access and filters. After confirming an intentional change, rotate `visibilityKey` to
start a new inventory for the new scope. A missing database never authorizes deletion.

## Guarded soft deletion

The default `markDeletedTables: false` disables reconciliation. Deletion is limited to the standalone CLI, catalog tables and the exact UUID set approved for the current invocation.

- Set `visibilityKey` to a stable, non-secret version of the read principal and its scope. Change it whenever privileges change. The connector cannot detect every silent permission change.
- Omit all three CLI filter mappings for deletion. Explicit `{}` and `{includes: [], excludes: []}` still hold deletion as `SCOPE_UNCERTAIN`, even though they match every asset for discovery and visibility checks.
- Use an unfiltered, complete view, a fixed `statePath`, `verifyCollectionIdentity: true`, `missingSuccessfulRuns` of at least 2 and an explicit positive `maxDeletesPerRun` (default 0). A changed scope starts a new observation history.
- Run without approvals first. Review `deletion.tables`, verify the corresponding UUIDs in OpenMetadata and investigate any loss of visibility. Incomplete scans, empty databases, lost database visibility, retries or a rename candidate hold deletion.
- The report shows the exact candidate count and up to 100 names, bounded further by a positive cap. When `deletion.truncated` is true, use `sync --candidate-report review.jsonl` without approvals to export every eligible FQN and ID. Use a fresh filename and only trust the file after a successful run. The review run never authorizes a deletion.
- A dedicated synchronous PyMilvus handler observes repeated stub calls and disables channel-level retries. `sourceRetries` includes `sdkRetries`. Missing RPC evidence (`unobservedReads`) or a retry resets the absence streak, including during final verification.
- Pass one `--approve-table-id` per reviewed catalog UUID after `sync`. A missing, extra or over-limit set authorizes no deletion. The connector re-lists the scope, checks individual source absence, verifies the catalog ID and definition digest, requests a non-recursive soft delete, then reads the deleted entity back.

The connector commits the reviewed target identity before each DELETE. If a response is lost,
the next run with verified service ownership and the same binding and deletion settings reads the UUID including
deleted entities. A matching tombstone retires its journal entry once. A matching active table
starts a fresh absence streak. An uncertain or mismatched result blocks reconciliation and
requires investigation. Recovery never replays the previous DELETE.

No cross-system transaction exists. Stop competing writers during maintenance. A failure during a batch can leave earlier, already verified soft deletes in place. Inspect the report, the catalog and the journal before resuming. The connector never deletes a Milvus object or hard-deletes a catalog entity.
