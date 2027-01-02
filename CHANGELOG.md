# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- Lineage registries now accept quoted names containing dots in `upstream` and `pipeline`. For example, `"ext.east".db.src.data` refers to the service `ext.east`. The connector keeps the quotes during catalog lookup.
- Sync now reports `TABLE_READBACK` and keeps the previous checkpoint if a preserved table or column extension changes between a Boolean and a number, including inside lists and objects.

## [0.2.3] - 2027-01-02

### Fixed

- Catalog search now reports `INVALID_SEARCH_DEFINITION` for malformed field lists and nested children instead of silently skipping fields or returning a generic error.

## [0.2.2] - 2027-01-02

### Fixed

- Full sync now removes and verifies old alias assignments before publishing new owners. Alias swaps and longer rotations no longer leave duplicate owners on retry.
- Sync no longer retains a stale vector index when a filtered scalar or JSON index reuses its name on another field. Refreshing automatic vector tags preserves glossary terms such as `MilvusVector.Retention`.
- Sync verifies the description of a newly created table before saving its checkpoint. A mismatch raises a readback error instead of overwriting catalog edits.
- If the final soft delete needs a readback retry, the connector keeps the verified deletion count but resets absence counts for the remaining tables. Those tables require fresh clean scans.
- Catalog search reports `INVALID_PAGE` for malformed scope types, non-null deletion flags that are not Boolean, or an active database in the selected service without a nonblank string `fullyQualifiedName`. It skips rows with a null service and tables with a null fully qualified name.
- Search rejects malformed field paths, Boolean vector dimensions and missing or non-Boolean function resolution flags. A stored `true` no longer matches `--dimension 1`.
- Search and sync reject duplicate keys in stored `milvusDefinition` JSON. Sync and recovery no longer accept `true` or `1.0` in place of `"format": 1`.
- The CLI rejects blank search filters and repeated keys in JSON filter options before connecting. The lineage registry reader rejects duplicate JSON keys but still merges repeated declarations in arrays.
- The example workflow runner rejects duplicate YAML keys and unsupported sink settings before it reads the token or starts ingestion.
- The standalone connector defers catalog reads to a later run when HTTP 503 includes an active `Retry-After` delay or date.

## [0.2.1] - 2026-12-19

### Changed

- Refresh Milvus-managed column descriptions without replacing catalog edits.
- Publish the tested distributions to PyPI when a stable GitHub release is published.

### Fixed

- Ignore count-only partition changes during collection verification when partition metadata is disabled.
- Report unstable catalog traversal instead of counting repeated table IDs in CLI search.
- Reject nonpositive vector dimensions in CLI search before contacting the catalog.
- Reject duplicate keys in CLI YAML configuration instead of silently applying the last entry.
- Reject malformed catalog page rows before returning search matches from that page.
- Report invalid or unsupported managed definition formats when searching catalog vectors.

## [0.2.0] - 2026-12-18

### Added

- Export the full deletion review list with `sync --candidate-report`.
- Report per-asset failures and warnings from ingestion workflows.

### Changed

- Verify service ownership, aliases, and nested column annotations before advancing the catalog checkpoint.
- Keep CLI soft deletion disabled by default, and verify pending deletions in the catalog after a lost response.

### Fixed

- Deduplicate lineage edges and close worker-owned HTTP sessions when ingestion completes.

See the [0.2.0 upgrade notes](https://github.com/brody-0125/openmetadata-milvus-connector/releases/tag/v0.2.0) for the required workflow configuration.

## [0.1.0] - 2026-12-17

### Added

- Discover Milvus metadata for OpenMetadata and search vector fields through the catalog.
- Provide a Python CustomDatabase source and the `om-milvus` CLI.

[Unreleased]: https://github.com/brody-0125/openmetadata-milvus-connector/compare/v0.2.3...HEAD
[0.2.3]: https://github.com/brody-0125/openmetadata-milvus-connector/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/brody-0125/openmetadata-milvus-connector/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/brody-0125/openmetadata-milvus-connector/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/brody-0125/openmetadata-milvus-connector/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/brody-0125/openmetadata-milvus-connector/releases/tag/v0.1.0
