"""FastAPI application factory and server entry point.

create_app() builds a configured FastAPI instance with CORS, routers, and
exception handlers. run_server() is the uv script entry point for
`mixd-api`.

When web/dist/ exists (frontend build output), the app also serves the
React SPA with a catch-all fallback to index.html for client-side routing.
"""

import asyncio
from collections.abc import AsyncGenerator
import contextlib
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from src import __version__
from src.config import get_logger
from src.interface.api.middleware import register_exception_handlers
from src.interface.api.routes.health import router as health_router

logger = get_logger(__name__)

# Fly kills the machine 300 seconds after SIGTERM (`kill_timeout`). Before the wait
# for renewals, uvicorn's drain can take 30 of them and the background tasks' drain
# 15. This leaves 15 for the rest of the shutdown. A renewal takes a second or so,
# and its own time limits end one that hangs.
SHUTDOWN_RENEWAL_TIMEOUT_SECONDS = 240.0

# Resolve web/dist/ relative to project root (3 levels up from this file)
_WEB_DIST = Path(__file__).resolve().parents[3] / "web" / "dist"


async def _reap_dead_operation_runs() -> None:
    """Finalize runs a dead process left durably ``running`` (v0.10.2.8).

    Interface merely wires the tick; the staleness rule, age bound, and the
    deliberate absence of a heartbeat column live in
    ``application/services/operation_run_reaper.py``. It runs as the table owner,
    because the runs belong to every user.
    """
    try:
        from src.application.services.operation_run_reaper import reap_dead_runs
        from src.application.system_runner import execute_system_use_case

        reaped = await execute_system_use_case(reap_dead_runs)
        if reaped:
            logger.warning("Reaped operation runs from a dead process", count=reaped)
    except Exception as e:
        logger.warning("Failed to reap dead operation runs", error=str(e))


async def _prune_expired_oauth_states() -> None:
    """Delete expired OAuth CSRF state rows that weren't consumed within their TTL."""
    try:
        # v0.6.5 credential carve-out: connector-OAuth state is the same
        # surface routes/auth.py already owns directly, not domain data.
        from src.infrastructure.persistence.repositories.oauth_states import (
            prune_expired_states,
        )

        await prune_expired_states()
    except Exception as e:
        logger.warning("Failed to prune expired OAuth states", error=str(e))


def _drain_sse_starlette_streams() -> None:
    """Tell sse-starlette the server is shutting down, so its streams drain.

    sse-starlette normally detects shutdown itself, two ways — both of which this
    process defeats. Its ``Server.handle_exit`` monkey-patch lands too late:
    uvicorn's ``capture_signals()`` binds the method *before* ``config.load()``
    imports this app, so the registered bound method predates the patch. Its
    fallback recovers the ``Server`` from ``signal.getsignal(SIGTERM).__self__``,
    which returns asyncio's trampoline once ``install_shutdown_handler`` has run.

    Setting the flag directly is the library's own documented substitute. Without
    it, an open ``/mcp`` stream (StreamableHTTP streams over sse-starlette) holds
    uvicorn's connection drain — which runs *before* lifespan shutdown — for the
    full ``--timeout-graceful-shutdown`` window.
    """
    from sse_starlette.sse import AppStatus

    AppStatus.should_exit = True


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    """Wire SSE progress subscriber to the global progress manager."""

    from src.config import setup_logging

    setup_logging()

    # Install the process-wide shutdown handlers (SIGTERM + SIGINT) once so
    # graceful shutdown is shared across all concurrent runs (replaces the former
    # per-run handler, whose per-run reset let a starting run wipe an in-flight
    # run's signal).
    from src.application.workflows.engine.executor import (
        add_shutdown_callback,
        install_shutdown_handler,
    )

    install_shutdown_handler()
    add_shutdown_callback(_drain_sse_starlette_streams)

    from src.config import log_startup_warnings

    log_startup_warnings()

    from src.application.services.progress_broker import get_progress_broker
    from src.interface.api.services.progress import (
        SSEProgressSubscriber,
        get_operation_registry,
    )

    registry = get_operation_registry()
    subscriber = SSEProgressSubscriber(registry)
    manager = get_progress_broker()
    sub_id = await manager.subscribe(subscriber)

    # Orphaned import-queue dirs (uploads a dead process never drained) are
    # swept off the ephemeral rootfs BEFORE the app starts serving — awaited
    # here, not queued with the startup tasks below, so no request can be
    # streaming a fresh upload (mkdtemp'd but not yet registered) while the
    # sweep walks the tempdir. A bounded glob+rmtree over local disk, so it
    # cannot meaningfully eat into Fly's health-check grace period the way
    # the DB-bound startup tasks would.
    from src.interface.api.services.import_queue import cleanup_orphaned_queue_dirs

    await asyncio.to_thread(cleanup_orphaned_queue_dirs)

    # Run DB-bound startup tasks in background so the server accepts
    # connections immediately. On cold starts (Fly machine + Neon DB waking
    # together), blocking here caused the server to miss Fly.io's health
    # check grace period.
    from src.infrastructure.persistence.database.rls_check import log_rls_enforcement

    startup_tasks = [
        asyncio.create_task(log_rls_enforcement()),
        asyncio.create_task(_prune_expired_oauth_states()),
        asyncio.create_task(_reap_dead_operation_runs()),
    ]

    # Long-lived sweeper that marks stalled workflow_runs rows as failed.
    # Recovers SIGINT-orphaned runs on its first tick after restart.
    from src.application.services.workflow_run_sweeper import run_sweeper_loop

    sweeper_task = asyncio.create_task(run_sweeper_loop(), name="workflow_run_sweeper")

    # Long-lived workflow/sync scheduler — polls due schedules and dispatches
    # them. The concrete run-lifecycle updaters are injected here (interface
    # layer) exactly as the CLI/API inject them into ExecuteWorkflowRunUseCase,
    # keeping the application-layer scheduler free of infrastructure imports.
    # A transient tick error (e.g. the schedules table not yet present during a
    # rolling deploy) is logged and swallowed by the loop, so the loop survives.
    from src.config import settings

    scheduler_task: asyncio.Task[None] | None = None
    if settings.scheduler.enabled:
        from src.application.services.run_lifecycle import (
            bump_heartbeat,
            update_node_status,
            update_run_status,
        )
        from src.application.services.scheduler import run_scheduler_loop

        # Every replica runs this loop; per-tick advisory locking inside the tick
        # ensures only one instance scans each tick (no leader wiring needed here).
        scheduler_task = asyncio.create_task(
            run_scheduler_loop(
                update_run_status=update_run_status,
                update_node_status=update_node_status,
                bump_heartbeat=bump_heartbeat,
            ),
            name="workflow_scheduler",
        )

    # Remote MCP (v0.9.5): the Streamable-HTTP session manager's task group
    # must be entered for the /mcp mount to serve requests; created in
    # create_app() when a signing key is configured, None otherwise. The exit
    # stack unwinds it after the finally block, so MCP stops last.
    from typing import cast

    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

    # getattr chain tolerates a bare/None app (the lifespan-logging test calls
    # lifespan(None) directly); only create_app()-built apps carry the manager.
    mcp_manager = cast(
        "StreamableHTTPSessionManager | None",
        getattr(getattr(_app, "state", None), "mcp_session_manager", None),
    )

    try:
        async with contextlib.AsyncExitStack() as stack:
            if mcp_manager is not None:
                await stack.enter_async_context(mcp_manager.run())
            yield
    finally:
        # Cleanup must run even if the lifespan body raises, so background
        # tasks and the progress subscription are never leaked on shutdown.
        logger.info("API server shutting down — cancelling background tasks")
        # Drain in-flight SSE operations FIRST, and explicitly: each one's
        # cancellation branch writes its terminal audit row, and that write needs a
        # live event loop + DB engine. Left to interpreter teardown it never lands —
        # the incident where a Fly-autostop SIGINT killed an import mid-flight and
        # the run stayed durably recorded as `complete` with empty counts. Bounded
        # by SHUTDOWN_DRAIN_TIMEOUT_SECONDS, which is *additive* to uvicorn's
        # `--timeout-graceful-shutdown`, not nested inside it: `Server.shutdown()`
        # waits for connections under that timeout and only then awaits the
        # lifespan shutdown, unbounded; stragglers are logged and abandoned.
        from src.interface.api.services.background import (
            SHUTDOWN_DRAIN_TIMEOUT_SECONDS,
            cancel_all_background_tasks,
        )

        await cancel_all_background_tasks(SHUTDOWN_DRAIN_TIMEOUT_SECONDS)
        sweeper_task.cancel()
        if scheduler_task is not None:
            scheduler_task.cancel()
        for task in startup_tasks:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sweeper_task
        if scheduler_task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await scheduler_task
        for task in startup_tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        # Whoever could ask for a renewal is gone now, and the database still answers.
        # The service may have ended the old refresh token, so a new one that isn't
        # stored would sign the user out.
        from src.infrastructure.connectors._shared.oauth import finish_renewals

        await finish_renewals(SHUTDOWN_RENEWAL_TIMEOUT_SECONDS)
        await manager.unsubscribe(sub_id)
        # Close cached Anthropic clients so their httpx2 pools don't leak on exit.
        from src.infrastructure.chat.anthropic_adapter import aclose_all_adapters

        await aclose_all_adapters()
        # Same teardown for the Spotify status probe's pooled GET /me client.
        from src.infrastructure.connectors.spotify.status import aclose_profile_client

        await aclose_profile_client()


def create_app() -> FastAPI:
    """Build and configure the FastAPI application.

    Returns a fully wired FastAPI instance with:
    - CORS configured for the Vite dev server
    - All API routers mounted under /api/v1
    - Global exception-to-error-envelope handlers
    - SSE progress subscriber wired via lifespan
    - Static file serving + SPA catch-all when web/dist/ exists
    """
    app = FastAPI(
        title="Mixd",
        description="Personal music metadata hub",
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    # CORS — configurable via CORS_ORIGINS env var or settings.server.cors_origins
    from src.config import settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.server.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "Accept"],
    )

    # Site auth gate — only active when NEON_AUTH_URL is set (production)
    if settings.server.neon_auth_url:
        from src.interface.api.auth_gate import NeonAuthMiddleware, parse_allowed_emails

        app.add_middleware(
            NeonAuthMiddleware,
            jwks_url=settings.server.neon_auth_jwks_url,
            allowed_emails=parse_allowed_emails(settings.server.allowed_emails),
        )

    # HTTP caching: ETags, Cache-Control, Server-Timing (pure ASGI — not BaseHTTPMiddleware)
    from src.interface.api.caching import CachingMiddleware, StaticCacheMiddleware

    app.add_middleware(CachingMiddleware)
    app.add_middleware(StaticCacheMiddleware)

    # Security headers — outermost layer (last add_middleware = first to run)
    from src.interface.api.security_headers import SecurityHeadersMiddleware

    app.add_middleware(SecurityHeadersMiddleware)

    # Exception → error envelope mapping
    register_exception_handlers(app)

    # Mount routers
    from src.interface.api.routes.account import router as account_router
    from src.interface.api.routes.albums import router as albums_router
    from src.interface.api.routes.apple_auth import router as apple_auth_router
    from src.interface.api.routes.artists import router as artists_router
    from src.interface.api.routes.assistant import router as assistant_router
    from src.interface.api.routes.auth import router as auth_router
    from src.interface.api.routes.chat import router as chat_router
    from src.interface.api.routes.connectors import router as connectors_router
    from src.interface.api.routes.imports import router as imports_router
    from src.interface.api.routes.now_playing import router as now_playing_router
    from src.interface.api.routes.operation_runs import (
        router as operation_runs_router,
    )
    from src.interface.api.routes.operations import router as operations_router
    from src.interface.api.routes.playlist_assignments import (
        router as playlist_assignments_router,
    )
    from src.interface.api.routes.playlists import router as playlists_router
    from src.interface.api.routes.plays import router as plays_router
    from src.interface.api.routes.reviews import router as reviews_router
    from src.interface.api.routes.schedules import router as schedules_router
    from src.interface.api.routes.settings import router as settings_router
    from src.interface.api.routes.stats import router as stats_router
    from src.interface.api.routes.sync import router as sync_router
    from src.interface.api.routes.tags import router as tags_router
    from src.interface.api.routes.tracks import router as tracks_router
    from src.interface.api.routes.workflows import router as workflows_router

    # Auth routes: callbacks at /auth/*, auth-url endpoints at /api/v1/connectors/*
    # Mounted without prefix — routes define their own paths
    app.include_router(auth_router)
    # Apple Music in-app MusicKit routes: musickit-config + token under
    # /api/v1/connectors/apple/* — same no-prefix convention
    app.include_router(apple_auth_router)

    # Remote MCP surface (v0.9.5). The APIRouters (JWKS, consent) register
    # unconditionally so the exported OpenAPI schema — and the Orval codegen
    # downstream of it — never depends on deployment config; their handlers
    # degrade to 404 when the surface is disabled. The protocol routes
    # (/authorize, /token, /mcp, RFC 9728) are raw Starlette routes invisible
    # to OpenAPI and mount only when a signing key is configured.
    from src.interface.api.routes.oauth_consent import router as oauth_consent_router
    from src.interface.api.routes.well_known import router as well_known_router

    app.include_router(account_router, prefix="/api/v1")
    app.include_router(well_known_router)
    app.include_router(oauth_consent_router, prefix="/api/v1")

    app.state.mcp_session_manager = None
    if settings.mcp_oauth.enabled:
        from typing import cast

        from mcp.server.auth.routes import create_protected_resource_routes
        from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
        from mcp.server.transport_security import TransportSecuritySettings
        from pydantic import AnyHttpUrl
        from starlette.routing import Route

        from src.interface.api.oauth.keys import get_signing_material
        from src.interface.api.oauth.routes import build_oauth_as_routes
        from src.interface.mcp.http import (
            build_mcp_asgi_app,
            resolve_request_user_id,
            transport_allowed_hosts,
            transport_allowed_origins,
        )
        from src.interface.mcp.server import build_server

        get_signing_material()  # fail fast on a malformed key at startup

        # In-app OAuth 2.1 authorization server: /authorize, /token,
        # /register, RFC 8414 metadata (all no-prefix, client-facing).
        app.router.routes.extend(build_oauth_as_routes())

        # RFC 9728 Protected Resource Metadata: the SDK route lands at
        # /.well-known/oauth-protected-resource/mcp (well-known prefix + the
        # resource's path); an alias at the bare path covers clients that
        # probe the path-less form. URLs are passed as strings so the metadata
        # model's url_preserve_empty_path keeps the issuer in its canonical
        # no-trailing-slash form (RFC 8414 comparison is exact-string; a
        # pre-built AnyHttpUrl would bake the slash in first).
        prm_routes = create_protected_resource_routes(
            resource_url=cast("AnyHttpUrl", settings.mcp_oauth.resource_uri),
            authorization_servers=[cast("AnyHttpUrl", settings.mcp_oauth.issuer_url)],
        )
        app.router.routes.extend(prm_routes)
        app.router.routes.append(
            Route(
                "/.well-known/oauth-protected-resource",
                endpoint=prm_routes[0].endpoint,
                methods=["GET", "OPTIONS"],
            )
        )

        # Streamable-HTTP transport at /mcp: stateless (any request on any
        # machine), identity per request from the validated bearer token, and
        # the DNS-rebinding guard pinned to the deployment's hosts (never the
        # SDK's localhost default, which would reject production traffic).
        # Registered as an exact-path Route with an ASGI endpoint — a Mount
        # would miss the bare `POST /mcp` every MCP client sends.
        session_manager = StreamableHTTPSessionManager(
            app=build_server(resolve_request_user_id),
            stateless=True,
            security_settings=TransportSecuritySettings(
                allowed_hosts=transport_allowed_hosts(),
                allowed_origins=transport_allowed_origins(),
            ),
        )
        app.state.mcp_session_manager = session_manager
        app.router.routes.append(
            Route("/mcp", endpoint=build_mcp_asgi_app(session_manager.handle_request))
        )

    app.include_router(health_router, prefix="/api/v1")
    app.include_router(stats_router, prefix="/api/v1")
    app.include_router(playlists_router, prefix="/api/v1")
    app.include_router(playlist_assignments_router, prefix="/api/v1")
    app.include_router(tracks_router, prefix="/api/v1")
    app.include_router(albums_router, prefix="/api/v1")
    app.include_router(artists_router, prefix="/api/v1")
    app.include_router(plays_router, prefix="/api/v1")
    app.include_router(now_playing_router, prefix="/api/v1")
    app.include_router(tags_router, prefix="/api/v1")
    app.include_router(workflows_router, prefix="/api/v1")
    app.include_router(connectors_router, prefix="/api/v1")
    app.include_router(imports_router, prefix="/api/v1")
    app.include_router(operations_router, prefix="/api/v1")
    app.include_router(operation_runs_router, prefix="/api/v1")
    app.include_router(reviews_router, prefix="/api/v1")
    app.include_router(schedules_router, prefix="/api/v1")
    app.include_router(sync_router, prefix="/api/v1")
    app.include_router(settings_router, prefix="/api/v1")
    app.include_router(chat_router, prefix="/api/v1")
    app.include_router(assistant_router, prefix="/api/v1")

    # Serve built frontend if web/dist/ exists
    _mount_static(app)

    return app


def _mount_static(app: FastAPI) -> None:
    """Mount static files and SPA catch-all when the frontend build exists."""
    if not _WEB_DIST.is_dir():
        return

    index_html = _WEB_DIST / "index.html"
    if not index_html.is_file():
        return

    # Serve Vite's hashed asset bundles
    assets_dir = _WEB_DIST / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    # SPA catch-all: any non-API, non-asset path returns index.html
    # so React Router can handle client-side routing.
    # Registered by calling the decorator as a plain function (rather than `@`)
    # so `spa_catchall` is referenced as an argument — that avoids pyright's
    # reportUnusedFunction on the inner handler without a suppression.
    async def spa_catchall(path: str) -> FileResponse:
        # Never intercept API routes — let FastAPI return its own 404/422
        if path.startswith("api/"):
            from fastapi import HTTPException

            raise HTTPException(status_code=404, detail="Not found")

        # Serve actual files from dist/ if they exist (e.g. favicon)
        # Security: resolve() + is_relative_to() prevents path traversal via %2e%2e
        file_path = _WEB_DIST / path
        if (
            path
            and file_path.resolve().is_relative_to(_WEB_DIST.resolve())
            and file_path.is_file()
        ):
            return FileResponse(str(file_path))
        return FileResponse(str(index_html))

    app.get("/{path:path}", include_in_schema=False)(spa_catchall)


# Module-level instance for uvicorn CLI: `uvicorn src.interface.api.app:app`
app = create_app()


def run_server() -> None:
    """Script entry point for `mixd-api`."""
    import uvicorn

    from src.config import settings

    uvicorn.run(
        "src.interface.api.app:app",
        host=settings.server.host,
        port=settings.server.port,
        reload=True,
        reload_dirs=["src"],
        reload_includes=["*.py"],
    )
