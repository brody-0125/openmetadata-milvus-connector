# Milvus metadata ingestion for OpenMetadata

Catalog Milvus collections and search for a vector field by dimension,
index and metric without reading any vectors. This independent connector
runs as a Python CLI or inside an OpenMetadata ingestion worker.

| Goal | Start here |
| --- | --- |
| Install the CLI and test connectivity | [Quick start](quickstart.md) |
| Register the service and verify a collection | [Ingest Milvus metadata](ingest-milvus-into-openmetadata.md) |
| Use an existing ingestion worker | [CustomDatabase workflow](custom-database-connector.md) |
| Find a compatible embedding field | [Vector database catalog](vector-database-catalog.md) |
| Interpret column types and dimensions | [Metadata mapping](milvus-metadata-mapping.md) |
| Try a local environment | [Docker Compose](docker-compose.md) |
| Diagnose a missing table | [Troubleshooting](troubleshooting.md) |

Review [configuration](configuration.md), [architecture](architecture.md)
and [tested versions](validation.md) before scheduling ingestion.
