"""Modern configuration management using Pydantic Settings.

This module provides type-safe configuration management with automatic
environment variable loading and validation using Pydantic Settings v2.13+.

The configuration is organized into logical groups:
- DatabaseConfig: Database connection string
- LoggingConfig: Console/file levels, rotation, stdlib log integration
- CredentialsConfig: Spotify and Last.fm API keys and secrets
- APIConfig: Rate limits, batch sizes, timeouts for external APIs
- CLIConfig: CLI table formatting widths
- ImportConfig: Import directories, play thresholds, batch processing
- MatchingConfig: Track matching confidence scores and thresholds
- FreshnessConfig: Cache TTLs for connector metadata
- ServerConfig: CORS and HTTP middleware
- SecurityConfig: Token encryption key
"""

from collections.abc import Mapping
import contextlib
import os
from pathlib import Path
import sys
from typing import Annotated, ClassVar, Final, Literal, Self, cast
from urllib.parse import parse_qs, urlparse

from dotenv import dotenv_values
from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


LOCAL_DATABASE_URL: Final = "postgresql+psycopg://mixd:mixd@localhost:5432/mixd"

# Hosts that mean "this developer's own machine". Everything else — Neon, Fly,
# a teammate's box — is remote. Deliberately not a substring match: `.local`
# mDNS names and container hostnames are other machines.
_LOCAL_DB_HOSTS: Final = frozenset({"localhost", "127.0.0.1", "::1"})


def database_host_and_mode(db_url: str) -> tuple[str, str]:
    """Split a database URL into ``(host, "local"|"remote")``.

    One definition of "local" for the ``whoami`` diagnostic and the
    default-user guard, so what the CLI reports and what the session layer
    enforces can never disagree.

    **Unknown means remote.** A URL this cannot parse is not evidence of
    safety, and the guard built on this is not on a hot path — failing closed
    costs a false alarm, failing open costs production rows. ``MIXD_USER_ID``
    is the documented way through either way.

    Handles libpq's ``?host=`` form, where a leading ``/`` is a unix socket
    directory (local) and anything else is a hostname — which is how
    ``postgresql:///neondb?host=ep-x.neon.tech`` reaches production while
    looking hostless.
    """
    parsed = urlparse(db_url.replace("+psycopg", ""))
    host = parsed.hostname or ""
    if not host:
        raw = (parse_qs(parsed.query).get("host") or [""])[0]
        if raw.startswith("/"):
            return raw, "local"  # unix socket on this machine
        host = raw
    if not host:
        return "unknown", "remote"
    return host, "local" if host.lower() in _LOCAL_DB_HOSTS else "remote"


# Pydantic-settings drops env-file keys whose prefix matches a nested field name
# (e.g. ``database_url`` is dropped because ``database`` is a nested model),
# regardless of ``env_nested_delimiter``. The custom ``transform_flat_env_vars``
# validator below routes flat keys into nested groups, but only sees keys that
# made it through pydantic's filter or are present in ``os.environ``.
#
# To make ``.env`` / ``.env.local`` work for *all* keys (including ``database_*``)
# regardless of cwd (e.g. when invoked from ``web/``), eagerly load both files
# into ``os.environ`` at import time. Precedence (highest first):
# shell-exported vars > ``.env.local`` > ``.env``.
def _load_dotenv_stack(root: Path) -> None:
    """Merge ``root``'s dotenv files into ``os.environ``, under the shell's values.

    A remote ``DATABASE_URL`` in a dotenv file counts only when the shell sets
    ``MIXD_USE_REMOTE_DB=1``. Without it the local database is used, so a
    command that names no database cannot reach production. The shell's own
    ``DATABASE_URL`` always counts: a deploy and CI set it that way.

    ``MIGRATION_DATABASE_URL`` is skipped. It outranks ``DATABASE_URL`` for work
    that runs as the owner, so a dotenv value would beat an exported local
    ``DATABASE_URL`` and send ``alembic`` to the remote database.
    """
    stack = {**dotenv_values(root / ".env"), **dotenv_values(root / ".env.local")}
    dotenv_url = stack.get("DATABASE_URL")
    # Read before the merge, so that a dotenv file cannot switch it on.
    use_remote = os.environ.get("MIXD_USE_REMOTE_DB") == "1"
    if (
        dotenv_url
        and not use_remote
        and not os.environ.get("DATABASE_URL")
        and database_host_and_mode(dotenv_url)[1] == "remote"
    ):
        os.environ["DATABASE_URL"] = LOCAL_DATABASE_URL
        # stderr: `mixd mcp serve` and `--format json` own stdout.
        print(
            "mixd: using the local database, not the remote one in the dotenv file "
            "(docs/guides/cli.md, Remote Mode).",
            file=sys.stderr,
        )
    for key, value in stack.items():
        if value is not None and key != "MIGRATION_DATABASE_URL":
            _ = os.environ.setdefault(key, value)


_load_dotenv_stack(_PROJECT_ROOT)

# =============================================================================
# CONSTRAINED TYPE ALIASES
# =============================================================================
# Reusable Annotated types for startup validation. Pydantic merges constraints
# from Annotated metadata with class-level Field(default=..., description=...).

Percentage = Annotated[float, Field(ge=0.0, le=1.0)]
PositiveFloat = Annotated[float, Field(gt=0.0)]
NonNegativeFloat = Annotated[float, Field(ge=0.0)]
PositiveInt = Annotated[int, Field(gt=0)]
NonNegativeInt = Annotated[int, Field(ge=0)]
ConfidenceScore = Annotated[int, Field(ge=0, le=100)]
SimilarityScore = Annotated[float, Field(ge=0.0, le=1.0)]

StdlibLogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class DatabaseConfig(BaseModel):
    """Database connection configuration.

    Pool and engine settings are hardcoded in db_connection.py and should
    not be user-tunable.
    """

    url: str = Field(
        default=LOCAL_DATABASE_URL,
        description="SQLAlchemy connection URL (postgresql+psycopg://).",
    )


class LoggingConfig(BaseModel):
    """Logging configuration for console and file output.

    Uses structlog in stdlib integration mode — Uvicorn/FastAPI logs
    flow through automatically. Console gets colorized output, file gets flat JSON.
    """

    console_level: StdlibLogLevel = Field(
        default="INFO",
        description="Minimum log level for console (stdout) output.",
    )
    file_level: StdlibLogLevel = Field(
        default="DEBUG",
        description="Minimum log level for the rotating JSON log file.",
    )
    log_file: Path = Field(
        default=Path("mixd.log"),
        description="Path to the application log file.",
    )
    rotation: str = Field(
        default="10 MB",
        description="Log file rotation trigger (e.g., '10 MB', '100 MB').",
    )
    retention: str = Field(
        default="1 week",
        description="How long rotated log files are kept (mapped to backup count).",
    )


class CredentialsConfig(BaseModel):
    """API credentials and authentication settings."""

    spotify_client_id: str = Field(
        default="",
        description="Spotify OAuth client ID. Required for all Spotify operations.",
    )
    spotify_client_secret: SecretStr = Field(
        default=SecretStr(""),
        description="Spotify OAuth client secret. Required for all Spotify operations.",
    )
    spotify_redirect_uri: str = Field(
        default="http://127.0.0.1:8888/callback",
        description="OAuth callback URL registered in the Spotify developer dashboard.",
    )

    lastfm_key: str = Field(
        default="",
        description="Last.fm API key. Required for scrobble history and play counts.",
    )
    lastfm_secret: SecretStr = Field(
        default=SecretStr(""),
        description="Last.fm API shared secret. Required for authenticated operations (love/unlove).",
    )
    lastfm_username: str = Field(
        default="",
        description="Last.fm username. Required for importing listening history.",
    )
    lastfm_password: SecretStr = Field(
        default=SecretStr(""),
        description="Last.fm password. Required for authenticated write operations.",
    )

    anthropic_api_key: SecretStr = Field(
        default=SecretStr(""),
        description="Anthropic API key. Required for the chat assistant; when "
        "unset the chat panel is disabled and the API returns CHAT_UNAVAILABLE.",
    )

    apple_team_id: str = Field(
        default="",
        description="Apple Developer Team ID. Required for Apple Music features.",
    )
    apple_key_id: str = Field(
        default="",
        description="MusicKit private key ID. Required for Apple Music features.",
    )
    apple_private_key: SecretStr = Field(
        default=SecretStr(""),
        description="MusicKit .p8 private key PEM content (not a file path). "
        "Required for Apple Music features.",
    )
    apple_origin: str = Field(
        default="",
        description="Web origin embedded in the developer token's 'origin' "
        "claim — restricts where the token is accepted from. Required for Apple "
        "Music features when NEON_AUTH_URL is set.",
    )

    tidal_client_id: str = Field(
        default="",
        description="Tidal OAuth 2.1 client ID. Required for Tidal features. "
        "BYO per deployment — register a free app at developer.tidal.com.",
    )
    tidal_redirect_uri: str = Field(
        default="",
        description="Primary OAuth callback URL registered in the Tidal "
        "developer dashboard — the WEB callback (e.g. "
        "http://localhost:5173/auth/tidal/callback, reaching the API's "
        "/auth/tidal/callback route through the Vite proxy in dev). No "
        "client secret field: Tidal is a PKCE public client (S256, "
        "mandatory for every client) — add a SecretStr field here only if "
        "the dashboard ever forces a confidential-client secret.",
    )
    tidal_cli_redirect_uri: str = Field(
        default="",
        description="Optional loopback redirect for the CLI browser "
        "fallback (e.g. http://127.0.0.1:8899/callback) — the one-shot "
        "local listener derives its port from it. Falls back to "
        "tidal_redirect_uri when unset; register BOTH URIs in the Tidal "
        "dashboard when using the CLI flow.",
    )


class ConnectorAPIConfig(BaseModel):
    """Per-connector API tuning: batch sizes, retry policy, rate limiting."""

    batch_size: PositiveInt = Field(
        default=50,
        description="Tracks per batch for API operations.",
    )
    concurrency: PositiveInt = Field(
        default=5,
        description="Maximum concurrent in-flight requests.",
    )
    rate_limit: PositiveFloat | None = Field(
        default=None,
        description="Request starts per second. None means no pacing — the "
        "shared limiter still brakes every in-flight call on a 429 window.",
    )
    max_concurrent: PositiveInt | None = Field(
        default=None,
        description="Cap on simultaneous in-flight calls, held by the shared "
        "limiter across each call's full retry loop (1 = serialize). None "
        "means no cap. Distinct from concurrency, which bounds fan-out "
        "batching and never paces.",
    )
    rate_remaining_header: str | None = Field(
        default=None,
        description="Response header naming the requests remaining in the "
        "service's rate window. Set to enable the success-path brake "
        "(apply_rate_headers); None disables it.",
    )
    rate_low_water: PositiveInt = Field(
        default=5,
        description="Success-path brake threshold: remaining headroom at or "
        "below this pauses the shared limiter until the deficit is earned "
        "back at the configured rate.",
    )
    retry_count: NonNegativeInt = Field(
        default=3,
        description="Retry attempts for transient API errors.",
    )
    retry_base_delay: NonNegativeFloat = Field(
        default=1.0,
        description="Exponential backoff base delay in seconds.",
    )
    retry_max_delay: PositiveFloat = Field(
        default=30.0,
        description="Maximum backoff delay in seconds.",
    )
    request_timeout: PositiveFloat = Field(
        default=15.0,
        description="HTTP request timeout in seconds.",
    )


class APIConfig(BaseModel):
    """External API configuration and rate limiting."""

    lastfm: ConnectorAPIConfig = Field(
        default_factory=lambda: ConnectorAPIConfig(
            batch_size=50,
            concurrency=200,
            rate_limit=4.5,
            retry_count=8,
            request_timeout=30.0,
            retry_max_delay=60.0,
        ),
        description="Last.fm API tuning. High concurrency + 4.5/s pacing sized to the archived ToS §4.4 rule (5 req/s per IP averaged over 5 minutes) — the current ToS drops the number and reserves discretionary throttling, so the historical figure stays as the conservative basis.",
    )
    spotify: ConnectorAPIConfig = Field(
        default_factory=lambda: ConnectorAPIConfig(
            batch_size=40,
            concurrency=50,
            rate_limit=12.0,
            retry_count=6,
            retry_base_delay=1.0,
            retry_max_delay=60.0,
        ),
        description="Spotify API tuning. batch_size is the most that /me/library takes in one request. Higher retry count + delay to survive rate limit windows during large library imports. Rate limit raised from 5/s after measuring zero 429s at a sustained 5.9/s burst; Spotify meters over an unpublished rolling 30s window, so the rate is self-correcting rather than exact — a 429 both honors Retry-After and brakes every concurrent caller via ConnectorRateLimiter.pause_for.",
    )
    # MusicBrainz sends X-RateLimit-{Limit,Remaining,Reset} but must NOT get a
    # rate_remaining_header: the header is undocumented, the window is ~1-2s,
    # and live probes (2026-08-28) saw `remaining` RISING across sequential
    # requests against limit 1200 — it reflects a shared/global bucket, not our
    # per-IP headroom, so a low-water brake would stall on strangers' traffic.
    musicbrainz: ConnectorAPIConfig = Field(
        default_factory=lambda: ConnectorAPIConfig(
            concurrency=5,
            rate_limit=1.0,
            retry_count=8,
            retry_max_delay=4.0,
        ),
        description="MusicBrainz API tuning. rate_limit=1.0 is MusicBrainz's documented 1 req/s policy, enforced process-wide by the shared ConnectorRateLimiter. It answers many requests with a 503 that says it is busy (23 of 32 in a probe of 2026-12-24), so it gets many tries a few seconds apart: 8 of them take about half a minute.",
    )
    apple: ConnectorAPIConfig = Field(
        default_factory=lambda: ConnectorAPIConfig(
            batch_size=25,
            concurrency=5,
            rate_limit=5.0,
        ),
        description="Apple Music API tuning. Apple publishes no rate limits; the quota attaches to the shared instance developer token (not per-user), so pacing stays conservative to protect every user behind it. batch_size matches the 25-code filter[isrc] cap.",
    )

    discogs: ConnectorAPIConfig = Field(
        default_factory=lambda: ConnectorAPIConfig(
            concurrency=1,
            rate_limit=0.7,
            max_concurrent=1,
            # Wire header arrives lowercase; httpx2 lookup is case-insensitive.
            rate_remaining_header="X-Discogs-Ratelimit-Remaining",
            rate_low_water=5,
            retry_count=4,
        ),
        description="Discogs API tuning. Discogs throttles by source IP: the "
        "whole instance (and anything sharing its egress) shares one "
        "authenticated 60/min bucket (25/min unauthenticated — a remaining "
        "value from an unauthenticated call describes that smaller ceiling; "
        "the brake paces the authenticated bucket), so calls serialize "
        "through the shared limiter's call slot (max_concurrent=1) and pace "
        "at ~42/min (0.7/s) under the ceiling, self-correcting from "
        "X-Discogs-Ratelimit-Remaining. Image fetches (i.discogs.com) ride a "
        "separate, undocumented bucket and are never paced or braked.",
    )

    tidal: ConnectorAPIConfig = Field(
        default_factory=lambda: ConnectorAPIConfig(
            concurrency=5,
            rate_limit=None,
        ),
        description="Tidal API tuning (v0.11.3 T1 scaffold). Tidal publishes "
        "no rate-limit numbers, so pacing is designed to Retry-After alone "
        "(rate_limit stays unset rather than an invented steady-state rate) "
        "with a conservative concurrency ceiling. The pause-only shared "
        "limiter still holds every in-flight call out of a 429's declared "
        "window, not just the call that hit it.",
    )

    listenbrainz: ConnectorAPIConfig = Field(
        default_factory=lambda: ConnectorAPIConfig(
            batch_size=50,
            concurrency=5,
            rate_limit=2.5,
            rate_remaining_header="X-RateLimit-Remaining",
        ),
        description="ListenBrainz API tuning. rate_limit=2.5 sits under the "
        "main API's measured unauthenticated policy (30 per 10s ≈ 3/s); the "
        "Labs host (spotify-id-from-metadata) publishes no numbers and sends "
        "no rate headers, so it inherits the same pacing through the one "
        "shared limiter. batch_size=50 borrows the main API's documented "
        "MAX_LOOKUPS_PER_POST=50 ceiling — Labs documents no batch maximum. "
        "rate_remaining_header arms the success-path brake for the main "
        "API's documented client-steered X-RateLimit-* headers; Labs "
        "responses carry none, so the brake is a no-op on today's "
        "Labs-only traffic.",
    )

    # Spotify-specific fields that don't fit the common shape
    spotify_large_batch_size: PositiveInt = Field(
        default=100,
        description="Batch size for Spotify endpoints accepting up to 100 items (e.g., library check).",
    )
    spotify_market: str = Field(
        default="US",
        description="ISO 3166-1 alpha-2 country code for track availability and content filtering.",
    )

    def for_connector(self, name: str) -> ConnectorAPIConfig:
        """Return the tuning block for a connector, by name.

        ``name`` is the connector package name. An unknown or non-connector
        name falls back to ``ConnectorAPIConfig`` defaults, so a connector
        without a declared block still gets sane batch sizes and retries.
        """
        block = getattr(self, name, None)
        if isinstance(block, ConnectorAPIConfig):
            return block
        return ConnectorAPIConfig()


class CLIConfig(BaseModel):
    """CLI display, formatting, and identity configuration."""

    user_id: str = Field(
        default="",
        description="User ID for CLI operations. Set MIXD_USER_ID for remote (Neon) mode. Empty = 'default' (local single-user).",
    )
    playlist_name_min_width: PositiveInt = Field(
        default=15,
        description="Minimum column width for playlist names in CLI tables.",
    )
    playlist_description_max_width: PositiveInt = Field(
        default=40,
        description="Maximum column width for playlist descriptions in CLI tables.",
    )
    playlist_description_truncation_length: PositiveInt = Field(
        default=37,
        description="Characters to keep before appending '...' when truncating. Should equal playlist_description_max_width minus 3.",
    )


class ImportConfig(BaseModel):
    """Import processing and data quality configuration."""

    imports_dir: Path = Field(
        default=Path("data/imports"),
        description="Directory where pending import files (e.g., Spotify GDPR exports) are placed for processing.",
    )
    imported_dir: Path = Field(
        default=Path("data/imports/imported"),
        description="Archive directory. Successfully processed files are moved here.",
    )

    # Play filtering thresholds (aligned with Last.fm scrobbling standards)
    play_threshold_ms: NonNegativeInt = Field(
        default=240000,
        description="Minimum playback duration (ms) to count as a 'play' when track duration is unknown. Fallback for play_threshold_percentage.",
    )
    play_threshold_percentage: Percentage = Field(
        default=0.5,
        description="Fraction of track duration (0.0-1.0) that must be played to count as a listen. Primary threshold; play_threshold_ms is the fallback.",
    )

    # Batch processing
    batch_size: PositiveInt = Field(
        default=1000,
        description="Items per batch for file import processing.",
    )
    retry_count: NonNegativeInt = Field(
        default=3,
        description="Retry attempts for transient processing errors during import.",
    )
    retry_base_delay: NonNegativeFloat = Field(
        default=1.0,
        description="Base retry delay in seconds for import processing errors.",
    )

    # Warning thresholds
    file_size_warning_mb: PositiveInt = Field(
        default=100,
        description="Emit a warning if an import file exceeds this size in MB.",
    )


class MatchingConfig(BaseModel):
    """Track matching and confidence scoring configuration."""

    # Three-zone classification thresholds
    auto_accept_threshold: ConfidenceScore = Field(
        default=85,
        description="Confidence above which matches are auto-accepted without review.",
    )
    review_threshold: ConfidenceScore = Field(
        default=50,
        description="Confidence above which matches are queued for human review (below auto_accept). Below this, matches are auto-rejected.",
    )

    # Similarity thresholds
    high_similarity_threshold: SimilarityScore = Field(
        default=0.9,
        description="String similarity ratio (0.0-1.0) above which titles or artists are considered effectively identical.",
    )

    # Phonetic matching
    phonetic_similarity_score: SimilarityScore = Field(
        default=0.85,
        description="Similarity score assigned when names match phonetically but not exactly (e.g., Björk vs Bjork).",
    )

    # Title similarity constants
    variation_similarity_score: SimilarityScore = Field(
        default=0.6,
        description="Similarity score assigned when titles are recognized as variations (remix, live, etc.).",
    )
    identical_similarity_score: SimilarityScore = Field(
        default=1.0,
        description="Similarity score assigned when titles are exact matches.",
    )


class ServerConfig(BaseModel):
    """HTTP server and middleware configuration."""

    host: str = Field(
        default="127.0.0.1",
        description=(
            "Bind address for the `mixd-api` dev server. Loopback by default; "
            "containers bind all interfaces via uvicorn's own --host 0.0.0.0."
        ),
    )
    port: int = Field(
        default=8000,
        ge=1,
        le=65535,
        description="Server port.",
    )
    cors_origins: list[str] = Field(
        default=["http://localhost:5173"],
        description="Allowed CORS origins. Defaults to Vite dev server. Add production domains when deploying.",
    )
    neon_auth_url: str = Field(
        default="",
        description="Neon Auth service base URL. When set, all routes except health/auth require JWT. Empty = no auth (local dev).",
    )
    neon_auth_jwks_url: str = Field(
        default="",
        description="JWKS endpoint for JWT signature validation. Required when neon_auth_url is set.",
    )
    allowed_emails: str = Field(
        default="",
        description="Comma-separated email allowlist. Only these users can access the app. Empty = anyone with valid auth.",
    )
    apple_sign_in: bool = Field(
        default=False,
        description="Whether Neon Auth is set up for Sign in with Apple. The web app shows its Apple buttons only then.",
    )


class FreshnessConfig(BaseModel):
    """How long cached connector metadata stays valid before re-fetching.

    Used by enrichment to skip redundant API calls for recently-updated tracks.
    """

    lastfm_hours: NonNegativeFloat = Field(
        default=1.0,
        description="Hours before Last.fm play counts are re-fetched during enrichment.",
    )
    spotify_hours: NonNegativeFloat = Field(
        default=24.0,
        description="Hours before Spotify metadata is re-fetched.",
    )


class SecurityConfig(BaseModel):
    """Security configuration for data protection."""

    token_encryption_key: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "Fernet encryption key for OAuth tokens at rest. "
            "Generate via: python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'"
        ),
    )


class McpOAuthConfig(BaseModel):
    """Remote MCP OAuth configuration (v0.9.5).

    The remote MCP surface — the Streamable-HTTP transport at ``/mcp`` plus the
    in-app OAuth 2.1 authorization server — is enabled iff ``signing_key`` is
    set, mirroring the ``neon_auth_url`` gating pattern. Local stdio MCP
    (``mixd mcp serve``) is unaffected by any of these values.

    Access as ``settings.mcp_oauth.*``; override via ``MCP_OAUTH__*`` env or
    the flat aliases ``MCP_RESOURCE_URI`` / ``MCP_OAUTH_SIGNING_KEY``.
    """

    resource_uri: str = Field(
        default="http://localhost:8000/mcp",
        description="Canonical MCP resource URI — the RFC 8707 audience every "
        "access token is bound to. Production: https://mixd.me/mcp.",
    )
    signing_key: SecretStr = Field(
        default=SecretStr(""),
        description="Ed25519 private key for OAuth access-token signing, as "
        "PKCS8 PEM or base64-wrapped PEM (Fly-secret friendly). Empty = the "
        "whole remote-MCP surface is disabled. Generate via scripts in "
        "docs/deployment.md.",
    )
    issuer: str = Field(
        default="",
        description="OAuth issuer URL (RFC 8414). Empty = derived from "
        "resource_uri origin (e.g. https://mixd.me).",
    )
    allowed_hosts: list[str] = Field(
        default=["mixd.me", "mixd.fly.dev", "localhost", "127.0.0.1"],
        description="Host headers the MCP transport's DNS-rebinding guard "
        "accepts. Ports are matched permissively by the transport wiring.",
    )
    access_token_ttl_seconds: PositiveInt = Field(
        default=3600,
        description="Access-token lifetime. Starting point, revisit.",
    )
    refresh_token_ttl_seconds: PositiveInt = Field(
        default=2_592_000,
        description="Refresh-token lifetime (30 days). Rotated on every use.",
    )
    authorization_code_ttl_seconds: PositiveInt = Field(
        default=300,
        description="Authorization-code lifetime (RFC 6749 recommends <=10min).",
    )

    @property
    def enabled(self) -> bool:
        """Whether the remote MCP surface (transport + AS) is active."""
        return bool(self.signing_key.get_secret_value())

    @property
    def issuer_url(self) -> str:
        """Effective issuer: explicit setting or the resource URI's origin."""
        if self.issuer:
            return self.issuer.rstrip("/")
        parsed = urlparse(self.resource_uri)
        return f"{parsed.scheme}://{parsed.netloc}"


class SchedulerConfig(BaseModel):
    """In-process workflow/sync scheduler tuning.

    Accessed as ``settings.scheduler.*``; override via ``SCHEDULER__*`` env
    (e.g. ``SCHEDULER__ENABLED=false`` to turn the poll loop off in local dev).
    Fixed operational bounds (the per-tick batch cap) live in
    ``SchedulerConstants`` — these are the knobs an operator may tune.
    """

    enabled: bool = Field(
        default=True,
        description="Run the background scheduler poll loop in the API lifespan.",
    )
    max_sleep_seconds: PositiveInt = Field(
        default=6 * 60 * 60,
        description=(
            "Upper bound on how long the loop sleeps when nothing is due. The "
            "loop normally sleeps to the exact next fire time, so this only "
            "applies when no schedule and no outstanding claim exists; it caps "
            "the cost of clock drift and of writes made on another replica "
            "(a local write wakes the loop immediately). This replaced a fixed "
            "60s poll that existed to keep Neon's compute warm — the opposite of "
            "what we now want, since scale-to-zero needs 5 minutes of query "
            "silence and a sub-5-minute poll makes it unreachable."
        ),
    )
    max_concurrent_scheduled_runs: PositiveInt = Field(
        default=3,
        description="Concurrent dispatches a single poll tick may run.",
    )
    catchup: bool = Field(
        default=False,
        description=(
            "False: a schedule whose fire time was missed advances to the next "
            "future fire (no backfill). True: run one catchup fire, then advance."
        ),
    )
    dispatch_timeout_seconds: PositiveInt = Field(
        default=900,
        description=(
            "Live-cancellation bound on a single dispatch (asyncio.timeout). An "
            "overrunning dispatch is cancelled — freeing its semaphore slot — and "
            "recorded as a failure, so one wedged connector can't stall the whole "
            "tick. Must be below stuck_start_timeout_seconds (the dead-dispatch "
            "reaper's bound) so a hung-but-live dispatch is recorded as a real "
            "failure before the reaper would skip it. 15min covers a long "
            "incremental import without falsely cancelling it."
        ),
    )
    stuck_start_timeout_seconds: PositiveInt = Field(
        default=1800,
        description=(
            "DB-side bound for a DEAD dispatch (process killed before recording an "
            "outcome): a claim still held after this many seconds is reaped as a "
            "skip and advanced. Distinct from dispatch_timeout_seconds, which "
            "cancels a still-live dispatch. 30min is generous enough that a long "
            "Last.fm full-history import isn't falsely reaped."
        ),
    )

    @model_validator(mode="after")
    def _timeouts_ordered(self) -> Self:
        """The live-cancellation bound must trip before the dead-dispatch reaper.

        Both field docstrings assert ``dispatch_timeout_seconds <
        stuck_start_timeout_seconds``; enforce it so a misconfiguration can't
        silently invert the two. If the live bound were >= the reaper's bound, a
        hung-but-live dispatch would be reaped as a benign skip before
        ``asyncio.timeout`` cancels it and records the real failure.
        """
        if self.dispatch_timeout_seconds >= self.stuck_start_timeout_seconds:
            raise ValueError(
                "dispatch_timeout_seconds must be < stuck_start_timeout_seconds "
                f"(got {self.dispatch_timeout_seconds} >= "
                f"{self.stuck_start_timeout_seconds})"
            )
        return self


type EffortLevel = Literal["low", "medium", "high", "xhigh", "max"]

# Models that accept a {"role": "system"} entry inside `messages`. Notably
# excludes Sonnet 5 — the documented CHAT__MODEL_ID override — which 400s on it.
_MID_CONVERSATION_SYSTEM_MODELS = frozenset({
    "claude-opus-5",
    "claude-opus-4-8",
    "claude-fable-5",
    "claude-mythos-5",
})

# max_tokens caps thinking AND response text together, so the ceiling has to
# track effort. Anthropic's guidance for xhigh/max on Opus 5 is "start at 64k";
# the lower levels want a tighter runaway ceiling than one shared default gave
# them. These are ceilings, not spend commitments — billing follows tokens
# actually generated, and effort is what drives that.
_MAX_TOKENS_BY_EFFORT: Mapping[EffortLevel, int] = {
    "low": 8_192,
    "medium": 16_384,
    "high": 32_768,
    "xhigh": 64_000,
    "max": 64_000,
}


class ChatConfig(BaseModel):
    """Chat-assistant (agentic workspace) configuration.

    The model is user-configurable via ``CHAT__MODEL_ID`` so switching between
    ``claude-opus-5`` (default) and the cheaper ``claude-sonnet-5`` is an env
    change, not a code change. The adapter sets ``thinking={"type": "adaptive"}``
    explicitly regardless: adaptive is the default on both Opus 5 and Sonnet 5,
    but it is NOT on Opus 4.8/4.7 (which run thinking-off when the field is
    omitted), so stating it keeps the request correct across model overrides.

    ``max_tokens`` is derived from ``effort`` (see :meth:`max_tokens_for`)
    because the cap covers thinking and response text together: a 16k ceiling
    that was fine at ``high`` truncates mid-answer at ``xhigh``.
    """

    model_id: str = Field(
        default="claude-opus-5",
        description="Anthropic model ID. Set CHAT__MODEL_ID=claude-sonnet-5 for "
        "lower per-token cost. Adaptive thinking is set explicitly regardless.",
    )
    max_turns: PositiveInt = Field(
        default=24,
        description="Max model turns per request before the agentic loop stops.",
    )
    max_tokens: PositiveInt | None = Field(
        default=None,
        description="Hard override for max output tokens per model turn. Leave "
        "unset to derive from effort (see max_tokens_for); set CHAT__MAX_TOKENS "
        "to cap spend regardless of the effort the user picked.",
    )
    effort: EffortLevel = Field(
        default="high",
        description="Default reasoning effort (output_config.effort). Overridable "
        "per request once the UI control lands in v0.9.2.",
    )
    rate_limit_requests: PositiveInt = Field(
        default=20,
        description="In-memory per-user request cap within the rate-limit window.",
    )
    rate_limit_window_seconds: PositiveInt = Field(
        default=60,
        description="Sliding window (seconds) for the per-user rate limiter.",
    )
    max_messages: PositiveInt = Field(
        default=50,
        description="Max messages accepted per request (mirrors the frontend cap).",
    )
    enable_code_execution: bool = Field(
        default=True,
        description="Expose the code-execution sandbox (programmatic tool calling) "
        "and mark read tools sandbox-callable. mixd is BYO-key, so each user pays "
        "their own sandbox-hour cost; disable to degrade cleanly to direct calls.",
    )
    subagent_max_turns: PositiveInt = Field(
        default=12,
        description="Max turns for the delegate_analysis research subagent loop.",
    )
    subagent_effort: EffortLevel = Field(
        default="low",
        description="Reasoning effort for the research subagent — always low, "
        "independent of the parent request's user-selected effort.",
    )

    @property
    def supports_operator_messages(self) -> bool:
        """Whether the configured model accepts a mid-conversation system turn.

        A ``{"role": "system"}`` entry inside ``messages`` is the non-spoofable
        operator channel — same cache behavior as a user turn, but the model
        treats it as operator authority rather than as something the user
        typed. Sonnet 5 rejects it outright (400 ``role 'system' is not
        supported on this model``), so the role is chosen per model rather than
        assumed.
        """
        return self.model_id in _MID_CONVERSATION_SYSTEM_MODELS

    def max_tokens_for(self, effort: EffortLevel) -> int:
        """Output-token ceiling for a turn at ``effort``.

        An explicit ``CHAT__MAX_TOKENS`` wins; otherwise the ceiling scales with
        effort, because the cap covers thinking plus response text.
        """
        return self.max_tokens or _MAX_TOKENS_BY_EFFORT[effort]


class Settings(BaseSettings):
    """Main application settings with environment variable support.

    Environment variables can be set using flat naming (current) or nested naming:
    - Flat: DATABASE_URL, CONSOLE_LOG_LEVEL, LASTFM_API_BATCH_SIZE
    - Nested: DATABASE__URL, LOGGING__CONSOLE_LEVEL, API__LASTFM_BATCH_SIZE

    The .env file is automatically loaded for development convenience.
    """

    model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(
        # Pydantic-settings applies env_file entries in order with last-wins:
        # .env first as a baseline, .env.local last so it overrides.
        # Paths anchored to the project root so cwd doesn't matter (e.g. when
        # invoked from web/).
        env_file=(
            _PROJECT_ROOT / ".env",
            _PROJECT_ROOT / ".env.local",
        ),
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        case_sensitive=False,
        extra="ignore",  # Ignore extra environment variables
        validate_default=True,  # Validate default values
        env_ignore_empty=True,  # Treat empty env vars (FOO=) as unset; use defaults
    )

    # Nested configuration groups
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    credentials: CredentialsConfig = Field(default_factory=CredentialsConfig)
    api: APIConfig = Field(default_factory=APIConfig)
    cli: CLIConfig = Field(default_factory=CLIConfig)
    import_settings: ImportConfig = Field(
        default_factory=ImportConfig
    )  # 'import' is a Python reserved word
    matching: MatchingConfig = Field(default_factory=MatchingConfig)
    freshness: FreshnessConfig = Field(default_factory=FreshnessConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    chat: ChatConfig = Field(default_factory=ChatConfig)
    mcp_oauth: McpOAuthConfig = Field(default_factory=McpOAuthConfig)

    # Top-level settings
    data_dir: Path = Field(
        default=_PROJECT_ROOT / "data",
        description="Application data directory. Anchored to the project root "
        "(not cwd) so an MCP server spawned with cwd=/ resolves it correctly.",
    )
    workflow_log_dir: Path = Field(
        default=Path("data/logs/runs"),
        description="Directory for per-workflow-run JSONL log files.",
    )

    # Flat env var → nested group routing.  {env_key: (group, field_key)}
    # Identity mappings (key == field) use None as shorthand for "keep name".
    _FLAT_ENV_ROUTES: ClassVar[dict[str, tuple[str, str | None]]] = {
        # Database
        "database_url": ("database", "url"),
        # Logging (renamed fields)
        "console_log_level": ("logging", "console_level"),
        "file_log_level": ("logging", "file_level"),
        "log_file": ("logging", "log_file"),
        # Credentials (identity — flat name matches field name)
        "spotify_client_id": ("credentials", None),
        "spotify_client_secret": ("credentials", None),
        "spotify_redirect_uri": ("credentials", None),
        "lastfm_key": ("credentials", None),
        "lastfm_secret": ("credentials", None),
        "lastfm_username": ("credentials", None),
        "lastfm_password": ("credentials", None),
        "anthropic_api_key": ("credentials", None),
        "apple_team_id": ("credentials", None),
        "apple_key_id": ("credentials", None),
        "apple_private_key": ("credentials", None),
        "apple_origin": ("credentials", None),
        "tidal_client_id": ("credentials", None),
        "tidal_redirect_uri": ("credentials", None),
        "tidal_cli_redirect_uri": ("credentials", None),
        # Server
        "server_host": ("server", "host"),
        "server_port": ("server", "port"),
        "cors_origins": ("server", None),
        # Neon Auth
        "neon_auth_url": ("server", None),
        "neon_auth_jwks_url": ("server", None),
        "allowed_emails": ("server", None),
        "apple_sign_in": ("server", None),
        # Security
        "token_encryption_key": ("security", None),
        # Remote MCP (v0.9.5)
        "mcp_resource_uri": ("mcp_oauth", "resource_uri"),
        "mcp_oauth_signing_key": ("mcp_oauth", "signing_key"),
        # CLI identity
        "mixd_user_id": ("cli", "user_id"),
    }

    @model_validator(mode="before")
    @classmethod
    def transform_flat_env_vars(cls, data: object) -> object:
        """Transform flat environment variables to nested structure.

        Handles flat env vars (DATABASE_URL, SPOTIFY_CLIENT_ID, etc.) and
        maps them to the nested structure expected by the models (database.url,
        credentials.spotify_client_id, etc.).

        Pydantic Settings v2 only passes .env file content through the model
        validator — OS environment variables bypass it and are matched directly
        by field name with env_nested_delimiter. This means flat env vars from
        the OS (e.g., on Fly.io where there are no .env files) would be missed.

        Both sources are therefore read, with ``os.environ`` taking precedence.
        JSON strings (e.g., '["url"]') are parsed so that complex types (list,
        dict) validate correctly.
        """
        import json
        import os

        if not isinstance(data, dict):
            return data
        env_data = cast("dict[str, object]", data)
        transformed: dict[str, dict[str, object]] = {}

        for env_key, (group, field_key) in cls._FLAT_ENV_ROUTES.items():
            # os.environ first, dotenv ``data`` only as fallback: the eager load
            # at the top of this module merges the dotenv stack into os.environ
            # *under* the shell, making it the only source that carries the full
            # shell > .env.local > .env precedence.
            dotenv_value = env_data.pop(env_key, None)
            os_value = os.environ.get(env_key.upper())
            # `or`, not `is not None`: env_ignore_empty treats `FOO=` as unset.
            value: object | None = os_value or dotenv_value
            if not value:
                continue

            # Parse JSON strings for complex types (lists, dicts)
            if isinstance(value, str) and value.startswith(("[", "{")):
                with contextlib.suppress(json.JSONDecodeError, ValueError):
                    value = cast("object", json.loads(value))

            transformed.setdefault(group, {})[field_key or env_key] = value

        # Merge per field, never per group. `env_data[group]` already holds
        # whatever pydantic-settings parsed from the nested `GROUP__FIELD` form,
        # so replacing the group wholesale drops every nested field no flat route
        # happens to mention. That is what took prod down at v0.10.2.13: one flat
        # `FILE_LOG_LEVEL` rebuilt the `logging` group and discarded the image's
        # `LOGGING__LOG_FILE`, sending the log file to a read-only directory.
        # A flat key still wins for its own field — it is the more specific
        # source — but only for that field.
        for group, values in transformed.items():
            existing = env_data.get(group)
            if isinstance(existing, dict):
                cast("dict[str, object]", existing).update(values)
            else:
                env_data[group] = values
        return env_data


# Singleton instance for application use
settings = Settings()


def ensure_data_dir() -> Path:
    """Return ``data_dir``, creating it on first use.

    Deliberately NOT an import-time ``mkdir``: an MCP server spawned with cwd=/
    on a read-only volume would crash at import. Callers that actually write
    under ``data_dir`` create it here lazily instead. (``data_dir`` is now
    absolute, so this is cwd-independent.)
    """
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return settings.data_dir


# =============================================================================
# HELPERS
# =============================================================================


def _normalize_database_url(url: str) -> str:
    """Normalize DATABASE_URL variants to the ``postgresql+psycopg://`` scheme.

    Handles common variants:
    - ``postgres://`` (Fly.io, Heroku) → ``postgresql+psycopg://``
    - ``postgresql://`` (plain) → ``postgresql+psycopg://``
    - ``postgresql+psycopg_async://`` (legacy mixd) → ``postgresql+psycopg://``

    psycopg3's ``+psycopg`` dialect works for both ``create_engine()`` and
    ``create_async_engine()`` — SQLAlchemy auto-selects sync/async mode.
    """
    if not url:
        return url
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql+psycopg_async://"):
        return url.replace("+psycopg_async://", "+psycopg://", 1)
    return url


def get_database_url() -> str:
    """Get the database URL, respecting runtime environment overrides.

    Reads from os.environ first to support test fixtures that modify
    DATABASE_URL after the settings singleton is created at import time.
    Falls back to the settings default. Normalizes all URL variants to
    ``postgresql+psycopg://``.
    """
    import os

    raw = os.environ.get("DATABASE_URL", "") or settings.database.url
    return _normalize_database_url(raw)


def get_owner_database_url() -> str:
    """Get the database URL of the role that owns the tables.

    ``MIGRATION_DATABASE_URL`` comes from the process environment only (see
    ``_load_dotenv_stack``). When it is unset, one role owns the tables and
    runs the app, so this is ``DATABASE_URL``.

    Raises:
        ValueError: The environment points at two different places. The owner
            can change or drop every table, so this refuses instead of picking
            one: a set-but-empty value would fall through to the dotenv URL,
            and a remote owner beside a local ``DATABASE_URL`` is a leftover.
    """
    for name in ("DATABASE_URL", "MIGRATION_DATABASE_URL"):
        if name in os.environ and not os.environ[name].strip():
            raise ValueError(f"{name} is set but empty. Unset it or give it a value.")

    raw = os.environ.get("MIGRATION_DATABASE_URL")
    if raw is None:
        return get_database_url()
    owner_url = _normalize_database_url(raw)
    if (
        database_host_and_mode(get_database_url())[1] == "local"
        and database_host_and_mode(owner_url)[1] == "remote"
    ):
        raise ValueError(
            "DATABASE_URL is local but MIGRATION_DATABASE_URL is remote. "
            "Unset MIGRATION_DATABASE_URL to work on the local database."
        )
    return owner_url


def get_sync_database_url() -> str:
    """Get a plain ``postgresql://`` URL for raw psycopg.connect() calls.

    Strips the SQLAlchemy driver suffix so the URL works with psycopg3
    directly (CLI completions, one-off scripts). Returns empty string
    if no URL is configured.
    """
    url = get_database_url()
    if not url:
        return ""
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def apple_credentials_set() -> dict[str, bool]:
    """Say for each environment variable that Apple Music needs whether it is set.

    A server that other people sign in to also needs the web origin: each browser
    gets the developer token, and a token without an origin works on any site.
    """
    credentials = settings.credentials
    needed = {
        "APPLE_TEAM_ID": bool(credentials.apple_team_id),
        "APPLE_KEY_ID": bool(credentials.apple_key_id),
        "APPLE_PRIVATE_KEY": bool(credentials.apple_private_key.get_secret_value()),
    }
    if settings.server.neon_auth_url:
        needed["APPLE_ORIGIN"] = bool(credentials.apple_origin)
    return needed


def log_startup_warnings() -> None:
    """Log warnings for unconfigured services. Called once at startup."""
    from src.config.logging import get_logger

    logger = get_logger(__name__)

    if not settings.credentials.spotify_client_id:
        logger.warning("Spotify not configured — Spotify features will be unavailable")
    if not settings.credentials.lastfm_key:
        logger.warning(
            "Last.fm not configured — scrobble and play count features will be unavailable"
        )
    apple_parts = apple_credentials_set()
    if any(apple_parts.values()) and not all(apple_parts.values()):
        missing = ", ".join(name for name, is_set in apple_parts.items() if not is_set)
        logger.warning(f"Apple Music partially configured — missing {missing}")
    tidal_parts = (
        settings.credentials.tidal_client_id,
        settings.credentials.tidal_redirect_uri,
    )
    if any(tidal_parts) and not all(tidal_parts):
        logger.warning(
            "Tidal partially configured — set both TIDAL_CLIENT_ID and "
            "TIDAL_REDIRECT_URI (or neither)"
        )
    if (
        settings.server.neon_auth_url
        and not settings.security.token_encryption_key.get_secret_value()
    ):
        logger.warning(
            "Token encryption not configured — OAuth tokens stored as plaintext. "
            "Set TOKEN_ENCRYPTION_KEY for production use."
        )


# =============================================================================
# MODERN SETTINGS API
# =============================================================================
# Use the settings object directly for all configuration access:
#   settings.api.lastfm.batch_size
#   settings.database.url
#   settings.credentials.spotify_client_id
# etc.
