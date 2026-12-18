"""Identity-checked Milvus fixtures for disposable server tests."""

from contextlib import contextmanager

import pytest


@contextmanager
def temporary_collections(o, prefix):
    from pymilvus import DataType, MilvusClient

    client = MilvusClient(**o.connection(o.databaseName))
    owned = {}
    try:
        for suffix in ("_retry", "_sdk"):
            name = prefix + suffix
            assert not client.has_collection(name, timeout=15)
            schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
            schema.add_field("id", DataType.INT64, is_primary=True)
            schema.add_field("pattern", DataType.FLOAT_VECTOR, dim=16)
            owned[name] = None
            client.create_collection(name, schema=schema, timeout=15)
            owned[name] = client.describe_collection(name, timeout=15)["collection_id"]
        yield list(owned)
    finally:
        failures = []
        try:
            for name, cid in owned.items():
                if cid is None:
                    failures.append(name + " (unconfirmed identity, check manually)")
                    continue
                try:
                    if client.describe_collection(name, timeout=15)["collection_id"] != cid:
                        failures.append(name + " (identity changed)")
                        continue
                    client.drop_collection(name, timeout=15)
                except Exception as error:
                    failures.append(f"{name} ({type(error).__name__})")
        finally:
            client.close()
        if failures:
            pytest.fail("Collection cleanup failed for " + ", ".join(failures))
