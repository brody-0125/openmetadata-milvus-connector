# Search a vector database catalog by field

After [ingestion](ingest-milvus-into-openmetadata.md), look for a single
field with a 384-element vector, cosine distance and HNSW index:

~~~sh
om-milvus --config local/connector.yaml search --dimension 384 --metric COSINE --algorithm HNSW
~~~

For the LoomAtlas `loom_20000` sample this selects `pattern`. Change only
the metric to `IP`. The `tone` field has IP but only 128 elements, so that
collection should yield no match. Search reads OpenMetadata and evaluates
the predicates on the same field. It never performs a similarity search.

Use [structured metadata](milvus-metadata-mapping.md) to inspect nested paths.
Matching dimensions alone cannot establish that two embedding models are
interchangeable. Configure an explicit model registry when that matters.
