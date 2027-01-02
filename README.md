# OpenMetadata Milvus Connector

[한국어](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/README.ko.md) · [Configuration](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/docs/configuration.md) · [Architecture](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/docs/architecture.md) · [Validation](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/docs/validation.md) · [Current release guide](https://github.com/brody-0125/openmetadata-milvus-connector/blob/main/RELEASING.md) · [Apache 2.0](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/LICENSE)

Discover Milvus collections in OpenMetadata and find the specific vector field that matches a dimension, metric, index and function. This independent Python connector works as a standalone CLI or an OpenMetadata `CustomDatabase` source.

Milvus access is limited to metadata reads. The connector never loads a collection, queries rows, samples vectors or runs a similarity search. It writes catalog entities in OpenMetadata and keeps verified checkpoints in local SQLite.

[How to ingest Milvus metadata into OpenMetadata](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/docs/ingest-milvus-into-openmetadata.md) · [All guides](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/docs/index.md)

| Milvus | OpenMetadata |
| --- | --- |
| Database | Database → synthetic schema `default` |
| Collection | Table |
| Field | Column |
| Vector dimension, index, metric | Table → `milvusDefinition` |

## Install from PyPI

With a Python 3.11 or 3.12 virtual environment activated, install the current release and check that the CLI is available:

~~~sh
python -m pip install --upgrade openmetadata-milvus-connector
om-milvus --help
~~~

For an exact version pin, use the install command in the corresponding [release notes](https://github.com/brody-0125/openmetadata-milvus-connector/releases). For a source checkout, see [Run the CLI from a checkout](#run-the-cli-from-a-checkout).

## Upgrade from 0.2.1 to 0.2.2

~~~sh
python -m pip install --upgrade openmetadata-milvus-connector==0.2.2
om-milvus --help
~~~

Omit unused search filters instead of passing empty strings. Check JSON filters, lineage registries and workflow YAML for duplicate keys. If you copied the example runner into a worker, update [the script](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/examples/run_workflow.py) alongside the package. The runner requires a synchronous `metadata-rest` sink with `enable_async_pipeline: false` and `bulk_sink_batch_size: 1`.

See the [0.2.2 fixes](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/CHANGELOG.md#022---2027-01-02) and [troubleshooting guide](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/docs/troubleshooting.md) if a previously accepted catalog record fails validation.

## Migration notes for 0.2.0

When upgrading an existing workflow from before 0.2.0, set `includeTables: true` and `includeCustomProperties: true` in [the pipeline](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/examples/workflow.yaml). Define each filter once. Set `includeTags: false` to skip automatic tags. The worker must be able to read the configured source class and shared property definitions.

- **Catalog integrity.** The connector checks service ownership, reserves aliases before writes and verifies nested column annotations before advancing a checkpoint. Duplicate lineage declarations produce one edge.
- **Deletion recovery.** CLI soft deletion stays off by default. Retries, lost database visibility and even empty CLI filter mappings block deletion. After a lost response, the next run checks the catalog before retiring the pending operation. See [UUID approval and recovery](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/docs/configuration.md#guarded-soft-deletion).
- **Connections and diagnostics.** Private CA and mutual TLS settings are validated. Workflow status includes per-asset failures and warnings. Database workers close owned HTTP sessions when they finish.
- **Large catalogs.** Candidate previews and search results have limits. Use `sync --candidate-report review.jsonl` to export the full review list. Field lookups reuse grouped index and function metadata.

## What you get

- A Milvus database maps to one OpenMetadata database and a synthetic `default` schema. A collection becomes a table. Aliases remain references on that table.
- `milvusDefinition` holds structured JSON with field IDs, vector dimensions and units, nested paths, index parameters, functions and aliases. `milvusVectors` gives a short display summary. `milvusDatabase` holds selected database properties.
- An exact catalog search checks every condition on the **same field**. A requested metric and algorithm must belong to the **same index**. Binary dimensions use bits, and sparse vectors have no invented dimension.
- A second read checks collection identity. Failed details hold the affected table at the last verified version. Unknown or re-created identities, annotation conflicts and unverified writes appear in the report.

## Run the CLI from a checkout

Use Python 3.11 or 3.12 in a fresh virtual environment. These commands start at the repository root with the environment activated.

~~~sh
python -m pip install .
mkdir local
cp examples/connector.yaml local/connector.yaml
~~~

On PowerShell, use `New-Item -ItemType Directory local` and `Copy-Item examples/connector.yaml local/connector.yaml`. Set both endpoints and choose a stable `instance` and `service`. The example selects the two 20,000-row [LoomAtlas](https://github.com/brody-0125/loomatlas) fixtures. Change or remove `tableFilterPattern` for your own collections.

Supply `MILVUS_TOKEN` and `OM_JWT` through the worker environment. For password authentication set `authType: password` and supply `MILVUS_USER` and `MILVUS_PASSWORD`. HTTPS is the default. See the [isolated local example](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/docs/configuration.md#local-development) for an unauthenticated development server.

~~~sh
om-milvus --config local/connector.yaml check
om-milvus --config local/connector.yaml init
om-milvus --config local/connector.yaml sync
om-milvus --config local/connector.yaml search --dimension 384 --metric COSINE --algorithm HNSW
~~~

`check` reads one matching detail per database and reports an empty or filtered selection. `init` registers the shared string properties and a CustomDatabase service. Use a bootstrap identity authorized for those changes. `sync` writes and verifies catalog records. `search` only reads OpenMetadata.

For the small LoomAtlas fixture, the last command returns the `pattern` field. The `tone` field has dimension 128 and metric IP, so changing only the metric to IP gives no 384-dimensional match.

~~~json
{"matches":[{"table":"textile_vectors.default.default.loom_20000","field":["pattern"],"type":"FLOAT_VECTOR","dimension":384,"unit":"ELEMENT"}]}
~~~

## Run in OpenMetadata

Install the connector alongside the matching ingestion SDK in a worker. Bootstrap the same service with `init`. Copy [workflow.yaml](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/examples/workflow.yaml) to `local/workflow.yaml`, configure the endpoints and mount a durable, writable directory for `statePath`. The provided runner injects `OM_JWT` in memory.

~~~sh
python examples/run_workflow.py local/workflow.yaml
~~~

Use the synchronous `metadata-rest` sink with batch size 1 and all deletion and override flags disabled. Existing entities receive version-checked patches. The worker owns catalog authentication and the sink. Do not schedule concurrent writers for the same service. See [workflow constraints](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/docs/configuration.md#openmetadata-workflow).

## Compatibility and tests

Functional tests covered OpenMetadata 2.1.2 and 2.0.5 with their matching ingestion SDKs, each against standalone Milvus 2.6.17 and 2.5.27 using PyMilvus 2.6.19. Feature exposure depends on the server. [Validation notes](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/docs/validation.md) distinguish the baseline reliability runs from the final functional checks.

~~~sh
python -m pip install -e ".[test]"
python -m pytest -q
ruff check src tests examples
ruff format --check src tests examples
~~~

The SDK tests run on ingestion 2.0.5.1 and 2.1.2.0 in dedicated CI jobs. The standalone CLI install
may skip them. Use [the integration instructions](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/docs/integration.md) for real server tests and the
[workflow configuration](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/docs/configuration.md#openmetadata-workflow) when upgrading an existing pipeline.
In particular, set `includeCustomProperties: true` and `includeTables: true` before running the workflow.

The connector is distributed under the [Apache License 2.0](https://github.com/brody-0125/openmetadata-milvus-connector/blob/v0.2.2/LICENSE). OpenMetadata, Milvus and their SDKs are separate dependencies with their own licenses. [LoomAtlas](https://github.com/brody-0125/loomatlas) is a separate CC0 1.0 dataset.
