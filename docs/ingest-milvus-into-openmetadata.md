# How to ingest Milvus metadata into OpenMetadata

Use the [quick start](quickstart.md) to install the CLI, configure both
endpoints and check one collection. The connector reads Milvus metadata
only. The following steps create or update catalog entities.

## Register the service

With a bootstrap identity allowed to register shared custom properties and
a CustomDatabase service, run once for the configured service:

~~~sh
om-milvus --config local/connector.yaml init
~~~

## Sync the selected collections

Use your ingestion identity. Keep one writer per service and persist the
SQLite checkpoint directory across runs. For a scheduled SDK worker,
follow the [CustomDatabase guide](custom-database-connector.md) instead of
running a second CLI writer.

~~~sh
om-milvus --config local/connector.yaml sync
~~~

Review individual failures and warnings before considering the sync complete.
Open the table under the service, Milvus database and synthetic `default`
schema. Compare the [mapped fields](milvus-metadata-mapping.md) with the
source schema. For the LoomAtlas sample, look for
`textile_vectors.default.default.loom_20000`.

## Verify the result

Run the [field search](vector-database-catalog.md) with a known dimension
and metric. Repeat the sync with unchanged input and verify that the
same table is still present. If it is missing, check the
[selection and identity settings](troubleshooting.md) before widening filters.
