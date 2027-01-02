# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- The example workflow runner now rejects repeated YAML keys before reading the token or creating a workflow. A later filter no longer silently replaces an earlier one.
- Preserve automated glossary terms such as `MilvusVector.Retention` when refreshing tags from the `MilvusVector` classification.
- Catalog search reports `INVALID_PAGE` if a database or table has a non-null `deleted` flag that is not a Boolean. The string `"false"` no longer silently hides results.
- Catalog search rejects Boolean vector dimensions before returning results. A stored `true` no longer matches `--dimension 1`.
- Reject duplicate keys in stored `milvusDefinition` JSON before returning search results, updating a table or advancing its checkpoint. Correct the stored definition before retrying.
- Reject duplicate JSON keys in registry files before reading Milvus or writing lineage. Repeated declarations in an array still produce a single edge.
- Catalog search rejects missing and non-Boolean function resolution flags before returning matches. A stored string such as `"false"` no longer binds an unresolved function to a vector field.
- Report `INVALID_PAGE` before requesting tables if an active database in the selected service has a missing, blank or non-string fully qualified name. Skip databases with a null service, as for an omitted service.
- Skip tables with a null service or fully qualified name during catalog search, just as for omitted fields. Report invalid scope types before returning results from that page.

- Reset absence counts for remaining tables when the last catalog soft delete needs a readback retry. Keep the verified deletion count and require fresh clean scans for the other tables.

- Verify the table description sent during creation before recording a successful sync. Missing or changed text now triggers a readback error without overwriting catalog edits.

- Remove stale vector index metadata when a filtered scalar or JSON index reuses the index name on another field.
- Reconcile alias swaps and longer rotations during a full sync. Verify removals before publishing new owners so retries can converge without duplicate claims.
- Reject malformed field paths in catalog searches instead of attributing an index or function to the wrong vector field.
- Reject empty or whitespace-only values for `search` text filters before contacting the catalog. Omit a filter to leave it unrestricted.
- Reject unsupported `milvusDefinition` versions during sync and recovery instead of treating JSON `true` or `1.0` as integer `1`.
- Defer OpenMetadata catalog reads when HTTP 503 includes an active `Retry-After` delay or date.
- Reject duplicate member names in JSON-encoded filter options before opening a connection.

## [0.2.2] - 2026-12-21

### Fixed

- Reject unsupported sink settings in the OpenMetadata example runner before starting ingestion.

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

[Unreleased]: https://github.com/brody-0125/openmetadata-milvus-connector/compare/v0.2.2...HEAD
[0.2.2]: https://github.com/brody-0125/openmetadata-milvus-connector/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/brody-0125/openmetadata-milvus-connector/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/brody-0125/openmetadata-milvus-connector/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/brody-0125/openmetadata-milvus-connector/releases/tag/v0.1.0
