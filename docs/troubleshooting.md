# Troubleshoot Milvus metadata ingestion

| Symptom | First check | Next step |
| --- | --- | --- |
| `SKIPPED_EMPTY_OR_FILTERED` | The example filter selects LoomAtlas names | Match a real collection in the selected database and repeat `check` |
| CLI works but the SDK fails | CLI uses `/api/v1`, SDK uses `/api` | Compare [worker settings](custom-database-connector.md) and installed SDK |
| Service binding conflict | Compare instance, service name and source class | Stop and inspect ownership before writing |
| State path cannot be locked | Look for an overlapping writer or read-only directory | Stop duplicate scheduling and verify directory permissions |
| Search returns no matches | Inspect the field path, dimension unit, index and metric together | Try [the control query](vector-database-catalog.md) |
| Catalog has no lineage | Lineage is optional and requires a registry | Check explicit upstream declarations in [configuration](configuration.md) |

Keep checkpoints when diagnosing failures. Redact credentials and endpoint
details before sharing logs. See [exception handling](architecture.md#exceptions-and-outcomes).
