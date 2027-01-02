# Troubleshoot Milvus metadata ingestion

| Symptom | First check | Next step |
| --- | --- | --- |
| `SKIPPED_EMPTY_OR_FILTERED` | The example filter selects LoomAtlas names | Match a real collection in the selected database and repeat `check` |
| CLI works but the SDK fails | CLI uses `/api/v1`, SDK uses `/api` | Compare [worker settings](custom-database-connector.md) and installed SDK |
| Service binding conflict | Compare instance, service name and source class | Stop and inspect ownership before writing |
| State path cannot be locked | Look for an overlapping writer or read-only directory | Stop duplicate scheduling and verify directory permissions |
| Search returns no matches | Inspect the field path, dimension unit, index and metric together | Try [the control query](vector-database-catalog.md) |
| Catalog has no lineage | Lineage is optional and requires a registry | Check explicit upstream declarations in [configuration](configuration.md) |

## After upgrading to 0.2.2

- **Search reports `INVALID_PAGE`.** Check the database and table rows in the affected page. For example, `"deleted": "false"` is a string. The catalog must return a Boolean such as `"deleted": false` or a null or absent value. An active database in the selected service also needs a nonblank `fullyQualifiedName`.
- **A stored definition fails validation.** Inspect the original `milvusDefinition` JSON before parsing it into a map. A parser that keeps only the last value can hide duplicate keys. Resolve the conflicting values at the source before retrying. Set `format` to the integer `1`, not `true` or `1.0`.
- **A catalog read stops with `HTTP_503`.** If the response includes a positive `Retry-After` delay or a future date, wait until that window ends before rerunning the command. The standalone connector does not sleep and retry that read during the delay.

Keep checkpoints when diagnosing failures. Redact credentials and endpoint
details before sharing logs. See [exception handling](architecture.md#exceptions-and-outcomes).
