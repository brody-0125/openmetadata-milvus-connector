"""Local, non-interactive entry point. The credential values are never CLI arguments."""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path

import yaml
from yaml.nodes import MappingNode

from .catalog import DEFINITION, Catalog, supported_format
from .config import Options, unique_json_members
from .contracts import Metadata
from .engine import Engine
from .errors import CatalogError, ConfigurationError, Problem
from .model import VECTORS, compact, matching, walk
from .search_window import unique_tables
from .transport import HTTP


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="om-milvus")
    ap.add_argument(
        "--config", required=True, type=Path, help="YAML with connector and catalog mappings"
    )
    cmds = ap.add_subparsers(dest="command", required=True)
    cmds.add_parser("init", help="Register custom properties and the CustomDatabase service")
    cmds.add_parser(
        "check", help="Test Milvus discovery and one matching detail per DB, without writing"
    )
    sync = cmds.add_parser("sync", help="Ingest and verify changes")
    sync.add_argument(
        "--approve-table-id",
        action="append",
        default=[],
        help="Explicit catalog UUID, only for configured soft deletion",
    )
    sync.add_argument(
        "--candidate-report",
        type=Path,
        help="Write the complete review list to a new JSONL file, without approvals",
    )
    search = cmds.add_parser("search", help="Match properties on one vector field in catalog metadata")
    search.add_argument("--limit", type=int, default=1000, help="Maximum returned matches (1 to 10000)")
    search.add_argument("--offset", type=int, default=0, help="Skip this many matching fields")
    search.add_argument("--dimension", type=int)
    for flag in ("vector-type", "metric", "algorithm", "function"):
        search.add_argument("--" + flag)
    return ap


class _ConfigLoader(yaml.SafeLoader):
    """Reject repeated explicit mapping keys before expanding YAML merges."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._checked_mappings: set[MappingNode] = set()

    def flatten_mapping(self, node: MappingNode) -> None:
        if node not in self._checked_mappings:
            self._checked_mappings.add(node)
            keys: set[object] = set()
            for key_node, _ in node.value:
                # Merge keys are special YAML tags, not regular mapping keys.
                key = (
                    ("yaml-merge",)
                    if key_node.tag == "tag:yaml.org,2002:merge"
                    else self.construct_object(key_node)
                )
                if key in keys:
                    raise ConfigurationError("DUPLICATE_CONFIGURATION_KEY")
                keys.add(key)
        super().flatten_mapping(node)


def load(path: Path) -> tuple[Options, dict]:
    try:
        with path.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ConfigurationError("CONFIGURATION_LIMIT")
        cfg = yaml.load(raw.decode("utf-8"), Loader=_ConfigLoader)
        if not isinstance(cfg, dict) or set(cfg) - {"connector", "catalog"}:
            raise ConfigurationError("UNKNOWN_SECTION")
        o = Options.parse(cfg["connector"])
        c = cfg.get("catalog", {})
        if (
            not isinstance(c, dict)
            or set(c) - {"url", "secure", "ca"}
            or type(c.get("secure", True)) is not bool
            or ("ca" in c and (not isinstance(c["ca"], str) or not c["ca"].strip()))
        ):
            raise ConfigurationError("INVALID_CATALOG_OPTIONS")
        return o, c
    except (ValueError, KeyError, TypeError, OSError, yaml.YAMLError):
        raise ConfigurationError("CONFIGURATION_UNREADABLE") from None


def _validate_search_fields(definition: Metadata) -> None:
    """Validate field metadata and paths before matching can return a partial result."""

    def check(path: object) -> None:
        if (
            not isinstance(path, list)
            or not path
            or not all(isinstance(part, str) and part.strip() for part in path)
        ):
            raise CatalogError("INVALID_SEARCH_DEFINITION", "search")

    for field in walk(definition["fields"]):
        if field["type"] in VECTORS:
            check(field.get("path"))
            # In Python, True == 1. A JSON flag is not a vector dimension.
            if isinstance(field.get("dimension"), bool):
                raise CatalogError("INVALID_SEARCH_DEFINITION", "search")
    for index in definition.get("indexes", []):
        check(index.get("path"))
    for function in definition.get("functions", []):
        if not isinstance(function, dict) or not isinstance(function.get("resolved"), bool):
            raise CatalogError("INVALID_SEARCH_DEFINITION", "search")
        if function["resolved"]:
            for role in ("inputs", "outputs"):
                paths = function.get(role)
                if not isinstance(paths, list):
                    raise CatalogError("INVALID_SEARCH_DEFINITION", "search")
                for path in paths:
                    check(path)


def execute(args: argparse.Namespace) -> dict:
    o, cfg = load(args.config)
    if args.command == "check":
        return Engine(o, None).check()
    if args.command == "search":
        if not 1 <= args.limit <= 10_000 or args.offset < 0:
            raise ConfigurationError("INVALID_SEARCH_WINDOW")
        if args.dimension is not None and args.dimension < 1:
            raise ConfigurationError("INVALID_SEARCH_DIMENSION")
        filters = (args.vector_type, args.metric, args.algorithm, args.function)
        if any(value is not None and not value.strip() for value in filters):
            raise ConfigurationError("INVALID_SEARCH_FILTER")
    if not cfg.get("url"):
        raise ConfigurationError("MISSING_CATALOG_URL")
    transport = HTTP(
        cfg["url"],
        os.getenv("OM_JWT"),
        secure=cfg.get("secure", True),
        ca=cfg.get("ca"),
        timeout=o.timeout,
    )
    cat = Catalog(transport, o.maxRetries)
    with ExitStack() as stack:
        stack.callback(transport.close)
        if args.command == "init":
            cat.init(o.service)
            return {"service": o.service, "status": "READY"}
        if args.command == "sync":
            if args.candidate_report is None:
                return Engine(o, cat, approved=args.approve_table_id).run()
            if (
                args.approve_table_id
                or not o.markDeletedTables
                or args.candidate_report.resolve() == Path(o.statePath).resolve()
            ):
                raise ConfigurationError("INVALID_CANDIDATE_REPORT")
            try:
                with args.candidate_report.open("x", encoding="utf-8") as report:

                    def emit(key: str, table_id: str) -> None:
                        report.write(compact({"table": key, "id": table_id}) + "\n")

                    return Engine(o, cat, on_candidate=emit).run()
            except OSError:
                raise ConfigurationError("CANDIDATE_REPORT_UNAVAILABLE") from None
        skip = args.offset
        result: list[Metadata] = []
        tables = stack.enter_context(unique_tables(cat.scan(o.service)))
        for t in tables:
            definition = (t.get("extension") or {}).get(DEFINITION)
            if definition is None:
                continue
            try:
                d = json.loads(definition, object_pairs_hook=unique_json_members)
            except (ValueError, TypeError, RecursionError):
                raise CatalogError("INVALID_SEARCH_DEFINITION", "search") from None
            if (
                not supported_format(d)
                or not isinstance(d.get("instance"), str)
                or not d["instance"]
            ):
                raise CatalogError("INVALID_SEARCH_DEFINITION", "search")
            if d.get("instance") != o.instance:
                continue
            _validate_search_fields(d)
            for v in matching(
                d,
                dimension=args.dimension,
                vector_type=args.vector_type,
                metric=args.metric,
                algorithm=args.algorithm,
                function=args.function,
            ):
                if skip:
                    skip -= 1
                    continue
                if len(result) == args.limit:
                    return {"matches": result, "nextOffset": args.offset + len(result)}
                result.append(
                    {
                        "table": t["fullyQualifiedName"],
                        "field": v["path"],
                        "type": v["type"],
                        "dimension": v.get("dimension"),
                        "unit": v.get("unit"),
                    }
                )
        return {"matches": result, "nextOffset": None}


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        result = execute(args)
        print(compact(result))
        return 0 if result.get("status", "SUCCESS") in ("SUCCESS", "READY") else 1
    except Problem as e:
        print(compact({"error": e.code, "stage": e.stage}), file=sys.stderr)
        return 2
    except Exception:
        print(compact({"error": "UNEXPECTED_ERROR", "stage": args.command}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
