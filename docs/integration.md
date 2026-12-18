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

## Disposable Docker example

Use a fresh isolated Linux Docker host with unused ports and no public ingress. The upstream
files publish development services on the host, specify fixed container names and bind-mount
state inside the working directory. Run these commands in a new directory. The tests run on
the host from a separate copy of the connector with the matching ingestion SDK installed.
This example pins [OpenMetadata 2.1.2](https://github.com/open-metadata/OpenMetadata/releases/tag/2.1.2-release)
and [Milvus 2.6.17](https://github.com/milvus-io/milvus/releases/tag/v2.6.17).

~~~sh
set -eu
curl -fsSL https://github.com/open-metadata/OpenMetadata/releases/download/2.1.2-release/docker-compose-postgres.yml -o om.yml
curl -fsSL https://github.com/milvus-io/milvus/releases/download/v2.6.17/milvus-standalone-docker-compose.yml -o milvus.yml
echo 'b2e4ac62c7d48fe85bd71c09636906afa5c55ccb2b9aab476a31b304eec412b3  om.yml' | sha256sum -c -
echo '2f4e99d102ec51b137503a63afaf7d115b462e8b069d0cf2cce75003df6da9c0  milvus.yml' | sha256sum -c -
export PIPELINE_SERVICE_CLIENT_ENABLED=false
docker compose -p omv-qa-catalog -f om.yml up -d --wait --wait-timeout 600 openmetadata-server
docker compose -p omv-qa-milvus -f milvus.yml up -d --wait --wait-timeout 300
curl -fsS http://127.0.0.1:8586/healthcheck
curl -fsS http://127.0.0.1:9091/healthz
~~~

Supply a short-lived token from this test catalog to the worker as `OM_JWT`. Run the server
tests below from the connector checkout. For the fault cases also run the following on the
disposable host. The name `milvus` is the network in this Milvus release file.

~~~sh
docker run --rm -d --name omv-qa-toxi --network milvus \
  -p 127.0.0.1:8474:8474 -p 127.0.0.1:19558:19558 \
  ghcr.io/shopify/toxiproxy:2.13.0 -host=0.0.0.0
curl -fsS http://127.0.0.1:8474/version
~~~

After testing, return to the directory with the two Compose files. Stop the proxy if it was
started and remove the two disposable projects. Bind-mounted data remains in that directory.
Discard the disposable workspace with its test data.

~~~sh
# Only when the optional fault proxy was started
docker stop omv-qa-toxi
docker compose -p omv-qa-milvus -f milvus.yml down -v
docker compose -p omv-qa-catalog -f om.yml down -v
~~~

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

## Optional network interruption

The [Toxiproxy](https://github.com/Shopify/toxiproxy) test creates and removes its own random
proxy on port 19558 and two empty collections. Use an isolated, unauthenticated development
Milvus with a small, stable default database. Other collections there are read for the inventory.
The test switches only its own proxy off and back on just before the final `has_collection`
call. It uses a temporary journal and an in-memory catalog throughout. No real catalog is required.
Run the two parameter sets sequentially on the same host as the published proxy ports.

~~~sh
export OM_MILVUS_FAULT_INJECTION=1
export OM_TOXIPROXY_API=http://127.0.0.1:8474
export OM_TOXIPROXY_UPSTREAM=milvus-standalone:19530
python -m pytest -q tests/integration/test_toxiproxy.py
~~~

A failed check or successful retry must hold deletion. An incomplete run additionally
requires a fresh inventory baseline. Two subsequent clean absences and exact approval
must result in exactly one soft deletion in the in-memory catalog. The separate offline
RPC tests verify an internal PyMilvus retry even when connector retries are set to zero.
