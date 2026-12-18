"""Keep the installed SDK, doubles and read-only boundary in agreement."""

import inspect

import pytest
from pymilvus import MilvusClient

from om_milvus.contracts import ALLOWED_READS, MilvusClientHandle

from .fakes import Connection


def test_client_port_is_exactly_the_runtime_allowlist():
    methods = {k for k in vars(MilvusClientHandle) if not k.startswith("_")}
    assert methods == ALLOWED_READS | {"close"}
    assert "__getattr__" not in vars(Connection)


@pytest.mark.parametrize("name", sorted(ALLOWED_READS | {"close"}))
def test_production_and_double_accept_the_port_call(name):
    method = inspect.signature(getattr(MilvusClientHandle, name))
    kwargs = {p: object() for p in method.parameters if p != "self"}
    for cls in (MilvusClient, Connection):
        inspect.signature(getattr(cls, name)).bind(object(), **kwargs)
