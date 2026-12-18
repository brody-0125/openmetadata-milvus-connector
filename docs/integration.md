# SDK and live verification

## Worker tests without network services

Use Python 3.12 in a separate virtual environment for each ingestion version. Run from the checkout.
The worker tests parse the example with the real ingestion SDK and exercise its source status API.
The catalog and Milvus data services are local doubles. The gRPC certificate tests use loopback sockets.

~~~sh
python -m pip install ".[test]" openmetadata-ingestion==2.1.2.0 pytz
python -m pip check
python -m pytest -q tests/test_workflow_sdk.py tests/test_sdk_*.py --junitxml=sdk.xml
python .github/scripts/check_sdk_tests.py sdk.xml
~~~

Repeat with `openmetadata-ingestion==2.0.5.1` in its own environment. CI installs the wheel and copies
only the tests and examples outside the checkout, so the source tree cannot shadow the installed package.
The CLI-only job omits ingestion dependencies.

## Opt-in server tests

Use **disposable development instances only**. Use matching server and ingestion versions, for example
OpenMetadata 2.1.2 with ingestion 2.1.2.0 or 2.0.5 with 2.0.5.1, and a standalone Milvus service.
Both endpoints must be accessible from the test worker. The tests create a random service, add any
missing connector property definitions, and create two empty, randomly named Milvus collections.
The fixture removes its own collections after checking their IDs and deletes its own test service
recursively after checking its ID. Shared property definitions remain. Discard the test instances
after the run. The connector's ordinary source path performs metadata reads only.

Supply `OM_JWT` through the test worker environment with permission to manage test services,
types and tables. Supply `MILVUS_TOKEN` if the test endpoint requires token authentication.
Do not use production credentials. The example addresses below refer to local development services.

~~~sh
export OM_MILVUS_INTEGRATION=1
export OM_TEST_API=http://127.0.0.1:8585/api/v1
export MILVUS_TEST_URI=http://127.0.0.1:19530
python -m pytest -q tests/integration/test_live.py
~~~

The first case uses both real services. It interrupts a single successful table readback, checks
that no checkpoint was advanced, adds a manual column annotation and runs the example workflow
twice. The workflow recovers the first table and creates the second. Both IDs and versions must
be stable on repeat, with the annotation intact.

The second case uses a real catalog with a simulated two-collection source. It drops the response
to a committed catalog soft delete. A later read must retire the pending operation once without
repeating the DELETE. The third case runs against both services and submits the same upstream
declaration twice. The connector must write a single table-level edge and leave it unchanged on
repeat. The catalog identity must be allowed to manage lineage. No case needs production rows
or a vector corpus.
