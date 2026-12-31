from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from om_milvus.catalog import HTTP, Catalog, http_error
from om_milvus.config import Problem


def test_explicit_registration_can_be_repeated(api):
    del api.objects["services/databaseServices", "samples"]
    api.objects["metadata/types", "table"]["customProperties"] = []
    api.objects["metadata/types", "database"]["customProperties"] = []
    catalog = Catalog(api)
    with pytest.raises(Problem, match="SERVICE_NOT_READY"):
        catalog.init("samples", register=False)
    assert not api.writes
    first = catalog.init("samples")
    assert len(api.writes) == 4
    assert catalog.init("samples") == first
    assert len(api.writes) == 4


def test_conflicting_custom_properties_are_never_repurposed(api):
    api.objects["metadata/types", "table"]["customProperties"][0]["propertyType"]["id"] = "different"
    with pytest.raises(Problem, match="INCOMPATIBLE_PROPERTY"):
        Catalog(api).init("samples")
    assert not api.writes


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 422])
def test_catalog_does_not_retry_permanent_http_failures(api, status):
    def deny(method, path, data):
        raise http_error(status)

    api.before = deny
    c = Catalog(api, attempts=3)
    with pytest.raises(Problem, match="HTTP_" + str(status)):
        c.request("GET", "/tables")
    assert c.calls == 1 and not c.retries


@pytest.mark.parametrize("status", [408, 429, 502, 503, 504])
def test_transient_catalog_get_obeys_budget(api, status, monkeypatch):
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)

    def busy(method, path, data):
        raise http_error(status)

    api.before = busy
    c = Catalog(api, attempts=2)
    with pytest.raises(Problem, match="HTTP_" + str(status)):
        c.request("GET", "/tables")
    assert c.calls == 3 and c.retries == 2 and waits == [0.25, 0.5]


@pytest.mark.parametrize("method", ["POST", "PATCH", "PUT", "DELETE"])
def test_writes_are_never_retried_blindly(api, method):
    def lose(method, path, data):
        raise http_error(503)

    api.before = lose
    c = Catalog(api, attempts=2)
    with pytest.raises(Problem, match="HTTP_503"):
        c.request(method, "/tables")
    assert c.calls == 1 and c.retries == 0


def test_http_authentication_and_tls_options_are_transport_only(monkeypatch):
    session = Mock(headers={})
    session.request.return_value = SimpleNamespace(status_code=200, content=b"{}", json=lambda: {})
    monkeypatch.setattr(requests, "Session", lambda: session)
    h = HTTP("https://example.invalid/api/v1", "synthetic", ca="root.crt", timeout=12)
    try:
        assert h.request("PATCH", "/tables/abc", []) == {}
        assert session.headers["Authorization"] == "Bearer synthetic"
        params = session.request.call_args.kwargs
        assert params["headers"]["Content-Type"] == "application/json-patch+json"
        assert (
            params["timeout"] == 12
            and params["verify"] == "root.crt"
            and params["allow_redirects"] is False
        )
    finally:
        h.close()
    session.close.assert_called_once()


@pytest.mark.parametrize(
    ("error", "code", "retryable"),
    [
        (requests.exceptions.SSLError, "TLS", False),
        (requests.exceptions.Timeout, "UNAVAILABLE", True),
        (requests.exceptions.ConnectionError, "UNAVAILABLE", True),
        (requests.exceptions.RequestException, "BAD_RESPONSE", False),
    ],
)
def test_transport_failures_are_sanitized(monkeypatch, error, code, retryable):
    session = Mock(headers={})
    session.request.side_effect = error("CANARY_FREE_TEXT")
    monkeypatch.setattr(requests, "Session", lambda: session)
    h = HTTP("https://example.invalid/api/v1", "synthetic")
    try:
        with pytest.raises(Problem) as caught:
            h.request("GET", "/tables", None)
        assert caught.value.code == code and caught.value.retryable is retryable
        assert "CANARY_FREE_TEXT" not in str(caught.value)
    finally:
        h.close()


@pytest.mark.parametrize(
    ("delay", "defer"),
    [
        ("120", True),
        ("Fri, 01 Jan 2100 00:00:00 GMT", True),
        ("0", False),
        ("Sun, 06 Nov 1994 08:49:37 GMT", False),
        ("later", False),
        ("", False),
        (None, False),
    ],
)
def test_503_get_respects_catalog_cooldown(monkeypatch, delay, defer):
    response = requests.Response()
    response.status_code = 503
    response._content = b"private detail"
    if delay is not None:
        response.headers["Retry-After"] = delay
    request = Mock(return_value=response)
    waits = []
    monkeypatch.setattr(requests.Session, "request", request)
    monkeypatch.setattr("time.sleep", waits.append)
    http = HTTP("https://catalog.example.invalid/api/v1", "fixture")
    try:
        catalog = Catalog(http, attempts=2)
        with pytest.raises(Problem, match="HTTP_503") as err:
            catalog.request("GET", "/tables")
        assert "private" not in str(err.value)
        assert err.value.retryable is not defer
        assert request.call_count == catalog.calls == (1 if defer else 3)
        assert catalog.retries == len(waits) == (0 if defer else 2)
    finally:
        http.close()
