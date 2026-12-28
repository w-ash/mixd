"""The base of the services' API clients: retries, pacing and suppressed errors."""

from collections.abc import Awaitable, Callable
from http import HTTPStatus
import time
from typing import ClassVar, Self

from attrs import define, field
import httpx2
from tenacity import AsyncRetrying, retry_all, retry_if_exception

from src.config import get_logger
from src.config.logging import logging_context
from src.config.telemetry import record_api_call
from src.infrastructure.connectors._shared.rate_limiting import (
    ConnectorRateLimiter,
    get_connector_rate_limiter,
)

# Get contextual logger
logger = get_logger(__name__).bind(service="connectors")


def _is_rate_limited(error: BaseException) -> bool:
    """True for a 429: the service did nothing with the request."""
    return (
        isinstance(error, httpx2.HTTPStatusError)
        and error.response.status_code == HTTPStatus.TOO_MANY_REQUESTS
    )


@define(slots=True)
class BaseAPIClient:
    """Shared base for API clients with retry, context propagation, and error suppression.

    Subclasses set _SUPPRESS_ERRORS and initialize _retry_policy in __attrs_post_init__.
    The _api_call() helper replaces @resilient_operation + the _with_retries layer.
    """

    _SUPPRESS_ERRORS: ClassVar[tuple[type[BaseException], ...]] = ()
    _retry_policy: AsyncRetrying = field(init=False, repr=False)

    @property
    def service_name(self) -> str:
        """Settings key for this client's service, e.g. ``"spotify"``."""
        return service_name_for_client(type(self))

    async def _api_call[T](
        self,
        operation: str,
        impl: Callable[..., Awaitable[T]],
        *args: object,
        suppress: tuple[type[BaseException], ...] | None = None,
        repeat: bool = True,
    ) -> T | None:
        """Execute API call with rate limiting, retry policy, context, and suppression.

        Operation name propagates via structlog contextvars into ALL nested log calls
        (httpx2 hooks, tenacity callbacks, _impl methods).

        Pacing wraps ``impl`` rather than the whole retry loop, so tenacity takes a
        token per attempt — retries are paced, not exempt from pacing. Services
        without a configured ``rate_limit`` get the unwrapped ``impl``.

        ``suppress`` overrides the class-level ``_SUPPRESS_ERRORS`` for this one
        call; ``None`` keeps the class default. Pass ``()`` when the caller must
        see retry-exhausted transport failures instead of a ``None`` that is
        indistinguishable from "the API answered with nothing" — the Last.fm
        enrichment reads depend on that distinction (v0.10.2.9 F5).

        ``repeat=False`` is for a call that does more when it runs twice: a create,
        an add, a move. A failed attempt can have worked, so only one that the
        service turned away with a 429 is sent again.

        Before an error is suppressed, ``_surface_suppressed_error`` gets one
        look at it: a subclass can promote a specific failure shape into a
        typed exception that raises instead of dissolving into ``None`` (the
        way Spotify's quota-exhausted 429 must — see the override there).

        Recorded time covers pacing waits and every retry attempt.
        """
        limiter = get_connector_rate_limiter(self.service_name)
        attempt = impl if limiter is None else _paced(limiter, impl)
        suppressed_types = self._SUPPRESS_ERRORS if suppress is None else suppress
        policy = (
            self._retry_policy
            if repeat
            else self._retry_policy.copy(
                retry=retry_all(
                    self._retry_policy.retry, retry_if_exception(_is_rate_limited)
                )
            )
        )
        started = time.perf_counter_ns()
        with logging_context(operation=operation):
            try:
                return await policy(attempt, *args)
            except Exception as exc:
                if isinstance(exc, suppressed_types):
                    replacement = self._surface_suppressed_error(exc)
                    if replacement is not None:
                        raise replacement from exc
                    return None
                raise
            finally:
                record_api_call(time.perf_counter_ns() - started)

    async def _call_now[T](
        self, operation: str, impl: Callable[..., Awaitable[T]], *args: object
    ) -> T:
        """Make a call that is wrong when it comes late: once, and without pacing.

        For a command to a device, and for a read that comes round again anyway. A
        queue of other calls or a pause after a 429 would hold it back. Every error
        is raised.
        """
        started = time.perf_counter_ns()
        with logging_context(operation=operation):
            try:
                return await impl(*args)
            finally:
                record_api_call(time.perf_counter_ns() - started)

    def _surface_suppressed_error(self, exc: Exception) -> Exception | None:
        """Translate an about-to-be-suppressed error into one that must surface.

        Default: nothing escapes (return ``None``). Subclasses override to
        recognize failure shapes whose suppression would strand the caller —
        the replacement is raised ``from`` the original instead of ``None``
        being returned.
        """
        del exc
        return None

    async def aclose(self) -> None:
        """Close underlying resources. Override for clients with connection pools."""

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()


def service_name_for_client(client_class: type[BaseAPIClient]) -> str:
    """Derive a client's service key from its connector package.

    ``src.infrastructure.connectors.spotify.client`` → ``"spotify"``. The
    connector package name is already the service identity everywhere else
    (``settings.api.spotify``, ``RetryConfig.service_name``), so no per-client
    declaration is needed. A package renamed out of step with the settings
    field silently drops that service's pacing — the mapping for every live
    client is pinned in
    ``tests/unit/infrastructure/connectors/test_base_api_call_rate_limit.py``.
    """
    package, _, _module = client_class.__module__.rpartition(".")
    return package.rpartition(".")[2]


def _paced[T](
    limiter: ConnectorRateLimiter, impl: Callable[..., Awaitable[T]]
) -> Callable[..., Awaitable[T]]:
    """Wrap an API implementation so every invocation first takes a token."""

    async def paced_impl(*args: object) -> T:
        await limiter.acquire()
        return await impl(*args)

    return paced_impl
