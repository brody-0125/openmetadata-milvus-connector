# OpenMetadata Milvus Connector

[한국어](README.ko.md) · [Configuration](docs/configuration.md) · [Architecture](docs/architecture.md) · [Validation](docs/validation.md) · [Releasing](RELEASING.md) · [Apache 2.0](LICENSE)

Discover Milvus collections in OpenMetadata and find the specific vector field that matches a dimension, metric, index and function. This independent Python connector works as a standalone CLI or an OpenMetadata `CustomDatabase` source.

Milvus access is limited to metadata reads. The connector never loads a collection, queries rows, samples vectors or runs a similarity search. It writes catalog entities in OpenMetadata and keeps verified checkpoints in local SQLite.

## What you get

- A Milvus database maps to one OpenMetadata database and a synthetic `default` schema. A collection becomes a table. Aliases remain references on that table.
- `milvusDefinition` holds structured JSON with field IDs, vector dimensions and units, nested paths, index parameters, functions and aliases. `milvusVectors` gives a short display summary. `milvusDatabase` holds selected database properties.
- An exact catalog search checks every condition on the **same field**. A requested metric and algorithm must belong to the **same index**. Binary dimensions use bits, and sparse vectors have no invented dimension.
- A second read checks collection identity. Failed details hold the affected table at the last verified version. Unknown or re-created identities, annotation conflicts and unverified writes appear in the report.

## Run the CLI

Use Python 3.11 or 3.12 in a fresh virtual environment. These commands start at the repository root with the environment activated.

~~~sh
python -m pip install .
mkdir local
cp examples/connector.yaml local/connector.yaml
~~~

On PowerShell, use `New-Item -ItemType Directory local` and `Copy-Item examples/connector.yaml local/connector.yaml`. Set both endpoints and choose a stable `instance` and `service`. The example selects the two 20,000-row [LoomAtlas](https://github.com/brody-0125/loomatlas) fixtures. Change or remove `tableFilterPattern` for your own collections.

Supply `MILVUS_TOKEN` and `OM_JWT` through the worker environment. For password authentication set `authType: password` and supply `MILVUS_USER` and `MILVUS_PASSWORD`. HTTPS is the default. See the [isolated local example](docs/configuration.md#local-development) for an unauthenticated development server.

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

Install the connector alongside the matching ingestion SDK in a worker. Bootstrap the same service with `init`. Copy [workflow.yaml](examples/workflow.yaml) to `local/workflow.yaml`, configure the endpoints and mount a durable, writable directory for `statePath`. The provided runner injects `OM_JWT` in memory.

~~~sh
python examples/run_workflow.py local/workflow.yaml
~~~

Use the synchronous `metadata-rest` sink with batch size 1 and all deletion and override flags disabled. Existing entities receive version-checked patches. The worker owns catalog authentication and the sink. Do not schedule concurrent writers for the same service. See [workflow constraints](docs/configuration.md#openmetadata-workflow).

## Compatibility and tests

The tested stack uses OpenMetadata 2.0.5, ingestion 2.0.5.1, PyMilvus 2.6.19 and standalone Milvus 2.6.17 or 2.5.27. Feature exposure depends on the server. [Validation notes](docs/validation.md) distinguish the baseline reliability runs from the final functional checks.

~~~sh
python -m pip install -e ".[test]"
python -m pytest -q
ruff check src tests examples
ruff format --check src tests examples
~~~

The SDK tests run on ingestion 2.0.5.1 and 2.1.2.0 in dedicated CI jobs. The standalone CLI install
may skip them. Use [the integration instructions](docs/integration.md) for real server tests and the
[workflow configuration](docs/configuration.md#openmetadata-workflow) when upgrading an existing pipeline.
In particular, set `includeCustomProperties: true` and `includeTables: true` before running the workflow.

The connector is distributed under the [Apache License 2.0](LICENSE). OpenMetadata, Milvus and their SDKs are separate dependencies with their own licenses. [LoomAtlas](https://github.com/brody-0125/loomatlas) is a separate CC0 1.0 dataset.
