# Milvus to OpenMetadata mapping

```mermaid
flowchart TD
    A["Milvus database"] --> B["Catalog database"]
    B --> C["Synthetic default schema"]
    D["Collection"] --> E["Table"]
    C --> E
    E --> F["Columns"]
    G["Scalar and vector fields"] --> F
    E --> H["milvusDefinition"]
    I["Dimensions, indexes and functions"] --> H
```

A collection alias remains a reference on the table. A nested path such
as `tiles.patch` is stored as separate components. Use `milvusDefinition`
for programmatic comparisons and `milvusVectors` for display.

| Source | Column | How to interpret the dimension |
| --- | --- | --- |
| FLOAT_VECTOR | ARRAY of FLOAT | Elements |
| BINARY_VECTOR | VARBINARY | Bits in the source, bytes for catalog length |
| SPARSE_FLOAT_VECTOR | UNKNOWN | No fixed dimension recorded |

See the [complete projection rules](architecture.md) and
[field-level query](vector-database-catalog.md).
