# Install the Milvus metadata connector

Use Python 3.11 or 3.12. You need a reachable Milvus deployment and an
OpenMetadata catalog. For a disposable setup see [Docker Compose](docker-compose.md).

~~~sh
python -m venv .venv
. .venv/bin/activate
python -m pip install openmetadata-milvus-connector
om-milvus --help
mkdir -p local
~~~

Save the following as `local/connector.yaml`. Replace both hosts, choose a
dedicated service name and keep the instance ID stable. Change the filter
to one collection you can read. The CLI URL ends in `/api/v1`.

~~~yaml
connector:
  service: textile_vectors
  instance: textile_dev_01
  uri: https://milvus.example.invalid:19530
  secure: true
  authType: token
  databaseName: default
  statePath: ./local/checkpoints.sqlite
  tableFilterPattern:
    includes: ['^loom_20000$']
  markDeletedTables: false
catalog:
  url: https://metadata.example.invalid/api/v1
  secure: true
~~~

Inject `MILVUS_TOKEN` and `OM_JWT` into the process environment through your
secret manager. See [authentication options](configuration.md) for password
or local development settings. From the same directory run:

~~~sh
om-milvus --config local/connector.yaml check
~~~

Check that a collection matched in the intended database. An empty selection
does not verify collection access. Continue to [catalog registration](ingest-milvus-into-openmetadata.md).
