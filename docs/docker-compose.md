# Test ingestion with Docker Compose

Use a disposable Linux host with no public ingress. The upstream Compose
files publish ports and persist state on the host. Keep test identities
and storage separate from production.

1. Follow the [pinned Compose setup](integration.md#disposable-docker-example)
   for OpenMetadata 2.1.2 and Milvus 2.6.17. Verify both downloaded digests
   and wait for the health checks.
2. Create a test collection or load [LoomAtlas](https://github.com/brody-0125/loomatlas)
   in the disposable Milvus instance. The connector does not create source data.
3. Install the [CLI](quickstart.md), then use the [local configuration](configuration.md#local-development)
   with the mapped host ports. Supply a short-lived test catalog token.
4. Run `check`, then [register and sync](ingest-milvus-into-openmetadata.md).
   Confirm the expected table and the negative metric test.
5. Stop the two projects from the directory containing the downloaded files.

~~~sh
docker compose -p omv-qa-milvus -f milvus.yml down
docker compose -p omv-qa-catalog -f om.yml down
~~~

Bind-mounted data remains on disk after shutdown.
