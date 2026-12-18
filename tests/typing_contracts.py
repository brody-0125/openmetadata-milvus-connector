"""Static checks, run with mypy. No services or SDK connection required."""

from typing import assert_type

from pymilvus import MilvusClient

from om_milvus.contracts import ClientFactory, Metadata, MilvusClientHandle
from om_milvus.reader import Reader, client_factory

from .fakes import Connection, Directory


def check_clients(sdk: MilvusClient, fake: Connection, source: Directory, reader: Reader) -> None:
    def check_handle(client: MilvusClientHandle) -> None:
        assert_type(client.has_collection(collection_name="c", timeout=1, retry_times=0), bool)
        assert_type(client.describe_collection(collection_name="c", timeout=1, retry_times=0), Metadata)
        assert_type(client.list_databases(timeout=1, retry_times=0), list[str])

    # Ensure mypy follows the unmarked vendor module instead of treating it as Any.
    assert_type(sdk.list_databases(), list[str])
    check_handle(sdk)
    check_handle(fake)
    factories: list[ClientFactory] = [source.factory, client_factory]
    assert_type(factories[0], ClientFactory)
    assert_type(reader.call("get_load_state", collection_name="c"), Metadata)
    assert_type(reader.call("list_collections"), list[str])
    assert_type(reader.call("has_collection", collection_name="c"), bool)
