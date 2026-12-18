"""Public diagnostics. Transport messages and original payloads never cross this boundary."""

from __future__ import annotations

from typing import ClassVar


class Problem(Exception):
    """Stable diagnostics for CLI JSON, workflow errors and checkpoint reporting."""

    default_stage: ClassVar[str] = "run"
    incomplete: ClassVar[bool] = False

    def __init__(self, code: str, stage: str | None = None, *, retryable: bool = False) -> None:
        self.code = code
        self.stage = stage or self.default_stage
        self.retryable = retryable
        super().__init__(f"{self.stage}/{self.code}")


class ConfigurationError(Problem):
    default_stage = "configuration"


class SourceError(Problem):
    default_stage = "source"


class CatalogError(Problem):
    default_stage = "catalog"


class StateError(Problem):
    default_stage = "state"


class InvalidMetadata(Problem):
    """Missing identity, invalid schema or an unexpected response shape."""

    default_stage = "normalize"


class IncompleteMetadata(Problem):
    """Some metadata was observed, but writing it would lose information."""

    default_stage = "attributes"
    incomplete = True


def http_error(status: int) -> CatalogError:
    if type(status) is not int or not 100 <= status <= 599:
        return CatalogError("BAD_RESPONSE")
    return CatalogError(f"HTTP_{status}", retryable=status in {408, 429, 502, 503, 504})


def _access_denied(exc: BaseException) -> bool:
    """A failed Connect may wrap a gRPC rejection in a generic unavailable error."""
    from grpc import RpcError, StatusCode

    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, PermissionError):
            return True
        if isinstance(current, RpcError):
            code = getattr(current, "code", None)
            if callable(code) and code() in (StatusCode.UNAUTHENTICATED, StatusCode.PERMISSION_DENIED):
                return True
        current = current.__cause__ or (
            current.__context__ if not current.__suppress_context__ else None
        )
    return False


def source_error(exc: Exception, action: str) -> Problem:
    """Classify locally. Untrusted exception text is never included in a report."""
    if isinstance(exc, Problem):
        return exc
    message = str(exc).casefold()
    denied = (
        "permission denied",
        "permission_denied",
        "not authorized",
        "not permitted",
        "unauthenticat",
        "authorization failed",
        "invalid credential",
        "authentication fail",
        "incorrect username",
        "invalid password",
        "auth check failure",
        "privilege not granted",
    )
    if _access_denied(exc) or any(key in message for key in denied):
        return SourceError("ACCESS_DENIED", action)
    if isinstance(exc, (AttributeError, NotImplementedError)) or any(
        key in message for key in ("unimplemented", "not supported", "unsupported operation")
    ):
        return SourceError("UNSUPPORTED", action)
    temporary = (
        "deadline",
        "unavailable",
        "timeout",
        "timed out",
        "failed to connect",
        "connection reset",
        "connection refused",
        "temporarily",
        "socket closed",
    )
    if isinstance(exc, (TimeoutError, ConnectionError)) or any(key in message for key in temporary):
        return SourceError("UNAVAILABLE", action, retryable=True)
    return SourceError("SOURCE_ERROR", action)
