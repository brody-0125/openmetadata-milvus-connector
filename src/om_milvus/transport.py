"""Standalone HTTP adapter. Sessions are per worker and closed after a run."""

from __future__ import annotations

import threading
from contextlib import ExitStack
from typing import Any

import requests

from .config import endpoint
from .contracts import Metadata
from .errors import CatalogError, ConfigurationError, http_error


def decode_response(resp: requests.Response) -> Metadata:
    if not 200 <= resp.status_code < 300:
        if resp.status_code == 429 and getattr(resp, "headers", {}).get("Retry-After"):
            # Defer to a later run rather than replaying a request during the server's cooldown.
            raise CatalogError("HTTP_429")
        raise http_error(resp.status_code)
    try:
        result = resp.json() if resp.content else {}
    except ValueError:
        raise CatalogError("BAD_RESPONSE") from None
    if not isinstance(result, dict):
        raise CatalogError("BAD_RESPONSE")
    return result


def transport_error(exc: BaseException) -> CatalogError:
    if isinstance(exc, requests.exceptions.SSLError):
        return CatalogError("TLS")
    if isinstance(
        exc,
        (
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
            requests.exceptions.ChunkedEncodingError,
        ),
    ):
        return CatalogError("UNAVAILABLE", retryable=True)
    return CatalogError("BAD_RESPONSE")


class HTTP:
    def __init__(
        self,
        url: str,
        jwt: str | None,
        *,
        secure: bool = True,
        ca: str | None = None,
        timeout: int = 30,
    ) -> None:
        self.base = endpoint(url, secure)
        if not self.base.endswith("/api/v1") or not jwt:
            raise ConfigurationError("CATALOG_SETTINGS")
        self.jwt, self.ca, self.timeout = jwt, ca or True, timeout
        self.local = threading.local()
        self.sessions: list[requests.Session] = []
        self.lock = threading.Lock()

    def bind_worker(self, cleanup: ExitStack) -> None:
        """Bind sessions created by this thread to its pool's lifetime."""
        self.local.cleanup = cleanup

    def _retire(self, session: requests.Session) -> None:
        with self.lock:
            self.sessions.remove(session)
        session.close()

    def request(self, method: str, path: str, data: Any = None) -> Metadata:
        if not path.startswith("/") or path.startswith("//"):
            raise CatalogError("INVALID_PATH")
        if not hasattr(self.local, "s"):
            s = self.local.s = requests.Session()
            s.headers.update({"Authorization": "Bearer " + self.jwt})
            with self.lock:
                self.sessions.append(s)
                if hasattr(self.local, "cleanup"):
                    self.local.cleanup.callback(self._retire, s)
        headers = {"Content-Type": "application/json-patch+json"} if method == "PATCH" else {}
        try:
            resp = self.local.s.request(
                method,
                self.base + path,
                json=data,
                timeout=self.timeout,
                headers=headers,
                verify=self.ca,
                allow_redirects=False,
            )
            return decode_response(resp)
        except (ValueError, requests.exceptions.RequestException) as exc:
            raise transport_error(exc) from None

    def close(self) -> None:
        for s in self.sessions:
            s.close()
        self.sessions.clear()
        self.local = threading.local()
