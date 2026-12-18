"""The SDK matrix checks generated types as well as running the actual workflow."""

from collections.abc import Iterator
from typing import assert_type

from metadata.generated.schema.api.data.createDatabase import CreateDatabaseRequest
from metadata.generated.schema.api.data.createDatabaseSchema import CreateDatabaseSchemaRequest
from metadata.generated.schema.api.data.createTable import CreateTableRequest
from metadata.generated.schema.metadataIngestion.workflow import Source
from metadata.ingestion.api.models import Either, StackTraceError
from metadata.ingestion.ometa.ometa_api import OpenMetadata

from om_milvus.source import MilvusSource

Request = CreateDatabaseRequest | CreateDatabaseSchemaRequest | CreateTableRequest


def check_source(config: Source, api: OpenMetadata) -> None:
    source = MilvusSource.create(config, api)
    assert_type(source, MilvusSource)
    stream = source._iter()
    assert_type(stream, Iterator[Either[Request]])
    item = next(stream)
    assert_type(item.left, StackTraceError | None)
    assert_type(item.right, Request | None)
    assert_type(config.type, str)
