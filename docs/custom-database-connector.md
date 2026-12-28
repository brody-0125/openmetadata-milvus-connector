# Run the Milvus CustomDatabase connector

Install the connector in the ingestion worker with the SDK version matching
the catalog. Review [tested combinations](validation.md) and complete the
CLI `init` step for the same service before starting the worker.

Copy [workflow.yaml](https://github.com/brody-0125/openmetadata-milvus-connector/blob/main/examples/workflow.yaml)
to `local/workflow.yaml` in a checkout. Configure the following:

- Keep `sourcePythonClass` set to `om_milvus.source.MilvusSource`. Match
  `serviceName` and `instance` to the CLI configuration. Use string values
  under `connectionOptions` and a writable, persistent `statePath`.
- Set the SDK host to the catalog URL ending in `/api`. Set each filter once.
  Enable `includeTables` and `includeCustomProperties`.
- Keep deletion and override flags off. Use a synchronous `metadata-rest`
  sink with batch size one so readback follows the write.

Inject the worker credentials described in [configuration](configuration.md).
From the checkout run:

~~~sh
python examples/run_workflow.py local/workflow.yaml
~~~

Check workflow status and [verify a field](vector-database-catalog.md)
before scheduling further runs. Do not overlap writers.
