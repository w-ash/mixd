"""Domain exception types.

Typed exceptions for domain-level error conditions. These replace stringly-typed
ValueError messages so the API layer can map specific exception types to
specific HTTP status codes without parsing error message text.
"""

from collections.abc import Iterable
from uuid import UUID


class DomainError(Exception):
    """Base class for domain-level errors."""


class NotFoundError(Exception):
    """Raised when a requested entity does not exist."""


class PlaylistAccessRefusedError(NotFoundError):
    """Raised when a service answers "not found" or "forbidden" for a playlist.

    The account has no access to the playlist. An outage or a rate limit is not
    a refusal and never raises this.
    """

    def __init__(self, connector: str, connector_playlist_identifier: str) -> None:
        super().__init__(
            f"{connector} playlist {connector_playlist_identifier} does not exist, "
            "or your account has no access to it"
        )


class PlaylistTracksUnavailableError(DomainError):
    """Raised when a service shows a playlist to the account but not its tracks."""

    def __init__(self, connector: str, playlist_name: str) -> None:
        super().__init__(
            f"{connector} does not show the tracks of '{playlist_name}' to your account"
        )


class ServiceUnavailableError(DomainError):
    """Raised when a music service gave no usable answer. A later retry can work.

    It says nothing about the entity that was asked about, so a caller must not
    read it as "no such entity" nor count the entity as looked up.
    """


class ToolExecutionError(DomainError):
    """Raised when a chat-assistant tool fails or is invoked incorrectly.

    The chat tool loop catches this and returns it to the model as an error
    tool result (never a stack trace), so the model can self-correct in-turn.
    """


class ActionExpiredError(DomainError):
    """Raised when a pending mutation confirmation has expired or never existed.

    The chat route maps this to the ``ACTION_EXPIRED`` SSE error code so the
    frontend can prompt the user to re-request the action.
    """


class ForbiddenError(DomainError):
    """Raised when a user tries to confirm or cancel another user's action."""


class MaxRoundsExceededError(DomainError):
    """Raised when the agentic tool loop exceeds its round budget."""


class ResponseTruncatedError(DomainError):
    """Raised when a model turn stops on ``max_tokens`` (output was truncated)."""


class ChatRefusedError(DomainError):
    """Raised when a model turn stops on ``refusal`` (safety systems declined)."""


class RateLimitExceededError(DomainError):
    """Raised when a user exceeds the in-memory chat rate limit."""


class ChatUnavailableError(DomainError):
    """Raised when the chat assistant is unconfigured (no ``ANTHROPIC_API_KEY``)."""


class AnthropicApiError(DomainError):
    """Wraps an error from the Anthropic SDK so the loop maps it to an SSE code."""


class InvalidApiKeyError(DomainError):
    """Raised when a user-supplied Anthropic API key fails format or auth checks.

    The assistant settings routes (v0.9.0.1 BYO-key) raise this when a pasted key
    is malformed or rejected by Anthropic; the API layer maps it to a 400
    ``INVALID_API_KEY`` envelope so the settings UI can surface it inline. The
    rejected key is never stored.
    """


class TracklistInvariantError(DomainError):
    """Raised when a tracklist violates workflow invariants."""


class TrackStillReferencedError(DomainError):
    """Raised when a track cannot be deleted because rows still point at it.

    The usual cause is a merge whose losing track another user's plays, likes
    or tags also use. Those rows are not the merging user's to move, and a
    delete would take them.
    """

    def __init__(self, track_id: UUID) -> None:
        super().__init__(
            f"Track {track_id} is also used by another library on this server, "
            "so it cannot be merged away. Nothing was changed."
        )
        self.track_id = track_id


class OptimisticLockError(DomainError):
    """Raised when a concurrent modification is detected (stale version)."""

    def __init__(self, entity_id: UUID, expected_version: int) -> None:
        super().__init__(
            f"Concurrent modification detected for entity {entity_id} "
            f"(expected version {expected_version})"
        )
        self.entity_id = entity_id
        self.expected_version = expected_version


class ConfirmationRequiredError(DomainError):
    """Raised when a destructive operation requires explicit user confirmation."""

    def __init__(
        self,
        message: str,
        *,
        removals: int,
        total: int,
        remaining: int,
        confirm_token: str | None = None,
    ) -> None:
        super().__init__(message)
        self.removals = removals
        self.total = total
        self.remaining = remaining
        # The freshly-computed staleness token the client must echo back to
        # proceed — pins the exact plan this confirmation is for.
        self.confirm_token = confirm_token


class WorkflowAlreadyRunningError(DomainError):
    """Raised when a workflow already has an active (pending/running) run.

    Enforced at the database via the ``uq_workflow_runs_active`` partial unique
    index: the run repository maps that constraint's ``IntegrityError`` to this
    exception so the API can answer 409 across every instance in a multi-machine
    deploy (an in-process guard could not). ``workflow_id`` is kept as a string
    for the JSON error body.
    """

    def __init__(self, workflow_id: str) -> None:
        super().__init__(f"Workflow '{workflow_id}' is already running")
        self.workflow_id = workflow_id


class ScheduleAlreadyExistsError(DomainError):
    """Raised when a user already has a schedule for the same target.

    Enforced at the database via the partial unique indexes
    ``uq_schedules_workflow_target`` / ``uq_schedules_sync_target`` (one schedule
    per ``(user_id, workflow_id)`` and per ``(user_id, sync_target)``). The
    schedule repository maps that constraint's ``IntegrityError`` to this
    exception so the API can answer 409 — mirrors ``WorkflowAlreadyRunningError``.
    ``target`` is a human-readable identifier for the JSON error body.
    """

    def __init__(self, target: str) -> None:
        super().__init__(f"A schedule for '{target}' already exists")
        self.target = target


class EnrichmentFailedError(DomainError):
    """Raised when a workflow enricher produces no metrics — a *total* failure
    (e.g. a Last.fm outage), as opposed to a partial one where some metrics
    still land.

    Replaces the old swallow-into-a-success-shaped-result behavior that let a
    COMPLETED run silently overwrite the Curator's playlist with 0 tracks. The
    executor's degrade path (``_RECOVERABLE_CATEGORIES``) catches it and passes
    the upstream tracklist through, so the run finishes visibly *degraded*
    rather than fake-successful. ``enricher`` is the node label for triage.
    """

    def __init__(self, enricher: str, reason: str) -> None:
        super().__init__(f"{enricher} enrichment failed: {reason}")
        self.enricher = enricher
        self.reason = reason


class EmptyOverwriteError(DomainError):
    """Raised when a destination node is asked to *overwrite* a playlist with an
    empty tracklist.

    A 0-track overwrite is destructive and almost always an upstream failure
    (an enrichment outage degraded, then a metric filter dropped every track),
    not an intentional "clear the playlist". The destination refuses it so the
    run fails loudly with the playlist intact, instead of silently wiping it.
    Append mode is unaffected — adding nothing is a harmless no-op.
    """

    def __init__(self, target: str) -> None:
        super().__init__(
            f"Refusing to overwrite '{target}' with 0 tracks — the pipeline "
            f"produced no tracks (likely an upstream enrichment/filter failure)"
        )
        self.target = target


class SpotifyAuthRequiredError(DomainError):
    """Raised when a Spotify access token is needed but none is stored.

    ``SpotifyTokenManager.get_valid_token`` is server-safe by construction: it
    never launches the interactive browser OAuth flow (an ``HTTPServer`` on
    127.0.0.1:8888 that would block the FastAPI worker forever and leak threads,
    since it runs inside the per-request auth flow). Instead it raises this, which
    the SSE seam surfaces as a clean terminal error and the CLI prints with a
    connect hint. Interactive connect (CLI ``mixd connectors auth spotify`` /
    the web OAuth callback) calls ``run_browser_auth`` / ``exchange_code`` directly.

    Also raised when a grant exists but lacks a scope the operation needs (a
    v0.10.1 recently-played poll on a pre-scope token). Both cases have the same
    remedy — re-run the connect flow — so they share the error; ``message``
    overrides the default text to say which one happened.
    """

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "Spotify is not connected. Connect it in the web UI or run "
            "`mixd connectors auth spotify`."
        )


class SpotifyReauthRequiredError(SpotifyAuthRequiredError):
    """Raised when the Spotify refresh grant itself has expired or been revoked.

    Spotify refresh tokens expire six months after the *original* authorization,
    and refreshing does not extend the window (policy 2026-06-18). Expiry
    surfaces as HTTP 400 ``invalid_grant`` on the refresh POST — the one place
    it can appear — so detection lives in ``SpotifyTokenManager._refresh_token``,
    which deletes the dead token (it can never succeed again) before raising.

    Subclasses ``SpotifyAuthRequiredError`` because the remedy is the same
    connect flow, so every existing catch site (the 409 API envelope, the play
    importers' auth-error paths) keeps working unchanged. The distinct type
    exists for the surfaces that must tell expected credential aging apart from
    "never connected": the connector status probe renders it as
    ``auth_error="reauth_required"`` (one-click Reconnect), and the error
    classifier marks it permanent so no retry loop chews on a dead grant.
    """

    def __init__(self) -> None:
        super().__init__(
            "Spotify authorization expired — reconnect Spotify in the web UI "
            "or run `mixd connectors auth spotify`."
        )


class SpotifyQuotaExhaustedError(DomainError):
    """Raised when Spotify answers 429 with ``reason: "QUOTA_EXCEEDED"`` (PDR-003).

    This is NOT ordinary per-user rate limiting: the quota is pooled across
    every user of the developer account, and Spotify does not clear it on
    ``Retry-After`` timescales — waiting and retrying only burns more of the
    pool. The error classifier marks the shape permanent so the retry loop
    fails fast, and the Spotify client raises this instead of suppressing the
    429 to ``None``, so batch operations abort on the first quota failure and
    the API/CLI surfaces can say what actually happened. Deliberately not a
    subclass of ``SpotifyAuthRequiredError`` — the reconnect remedy those
    carry does not apply; there is nothing the user can click to fix this.
    See docs/decisions/PDR-003-spotify-dev-mode-batch-endpoints.md.
    """

    def __init__(self) -> None:
        super().__init__(
            "Spotify API quota exhausted — the quota is pooled across all "
            "users of this developer account and will not clear on "
            "Retry-After timescales (PDR-003). Try again after the quota "
            "window resets."
        )


class LastfmAuthRequiredError(DomainError):
    """Raised when a Last.fm import is requested but no account is resolvable.

    The Last.fm username is resolved token-first: the stored OAuth token's
    ``account_name`` for *this* user wins over an explicit request username, which
    wins over the ``LASTFM_USERNAME`` env fallback (CLI/local-dev only). A web user
    with no connected Last.fm account and no env must fail cleanly here rather than
    silently importing whatever ``LASTFM_USERNAME`` points at — a cross-tenant leak.
    Surfaced as a clean terminal SSE error (via the seam) and a CLI connect hint.
    """

    def __init__(self) -> None:
        super().__init__(
            "Last.fm is not connected. Connect it in the web UI or run "
            "`mixd connectors auth lastfm`."
        )


class AppleMusicAuthRequiredError(DomainError):
    """Raised when an Apple Music call cannot authenticate and needs user action.

    Two shapes share the error because both have a re-connect (or re-configure)
    remedy, mirroring ``SpotifyAuthRequiredError``:

    - No Music User Token is stored for the user, or Apple answered 403 with a
      body indicating the user token expired or was revoked. MUTs cannot be
      refreshed — the only fix is the browser MusicKit re-authorization flow,
      so the client also records ``extra_data["reauth_required"]`` on the
      stored token for the connector status surface.
    - Apple answered 401, which rejects the instance's developer token — a
      server configuration problem (``APPLE_TEAM_ID``/``APPLE_KEY_ID``/
      ``APPLE_PRIVATE_KEY``), surfaced with its own message.
    """

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "Apple Music is not connected. Re-authorize it from the "
            "Integrations page."
        )


class TidalAuthRequiredError(DomainError):
    """Raised when a Tidal access token is needed but none is stored.

    Mirrors ``SpotifyAuthRequiredError``: ``TidalTokenManager.get_valid_token``
    is server-safe — it never launches an interactive flow, it raises this so
    the API surfaces map it to the 409 connect-hint envelope. Interactive
    connect is the web OAuth callback (``/auth/tidal/callback``).
    """

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message or "Tidal is not connected. Connect it from the Integrations page."
        )


class TidalReauthRequiredError(TidalAuthRequiredError):
    """Raised when the Tidal refresh grant is dead — expired or revoked.

    Tidal rotates refresh tokens on every refresh, and the provider treats a
    replayed (already-rotated) or revoked token as ``invalid_grant`` on the
    refresh POST — the one place grant death can appear. Detection lives in
    ``TidalTokenManager``: the dead token is compare-and-deleted (only if the
    stored refresh token is still the one that failed, so a stale flight
    never destroys a newer grant — the v0.11.2 Spotify pattern) before
    raising.

    Subclasses ``TidalAuthRequiredError`` because the remedy is the same
    reconnect flow; the distinct type lets the status probe and error
    classifier tell expected credential aging apart from "never connected".
    """

    def __init__(self) -> None:
        super().__init__(
            "Tidal authorization expired — reconnect Tidal from the Integrations page."
        )


class DiscogsAuthRequiredError(DomainError):
    """Raised when a Discogs call cannot authenticate and needs user action.

    Two shapes share the error, mirroring the other connectors'
    ``*AuthRequiredError`` types because the remedy is the same one-step
    reconnect:

    - No personal access token is stored for the user — Discogs has never
      been connected (or the token was deleted).
    - Discogs answered 401: the stored token was revoked or mistyped.

    Discogs auth is BYO personal access token (v0.11.1), so "reconnect"
    means entering a valid token from discogs.com/settings/developers.
    """

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "Discogs is not connected. Connect it from the Integrations "
            "page with a personal access token."
        )


class DiscogsInvalidTokenError(DiscogsAuthRequiredError):
    """Raised when a submitted Discogs personal access token fails live validation.

    The connect-time twin of ``InvalidApiKeyError`` (the assistant BYO-key):
    the PUT route and ``mixd discogs connect`` submit a candidate token, the
    token service probes it against ``/oauth/identity``, and a rejection (or
    an unreachable Discogs) raises this. The API layer maps it to a 400
    ``DISCOGS_INVALID_TOKEN`` envelope so the token form can surface the
    message inline — distinct from the parent's 409
    ``DISCOGS_AUTH_REQUIRED``, which means an *already-stored* credential is
    missing or expired. Subclasses ``DiscogsAuthRequiredError`` because the
    remedy is the same (enter a valid token), so existing catch sites — the
    CLI connect command's hint path — keep working unchanged.
    """


class ConnectorNotConnectedError(DomainError):
    """Raised by the import-route pre-flight when a connector has no stored token.

    A token-presence gate (HTTP 409 ``CONNECTOR_NOT_CONNECTED``) so a token-less
    user gets an immediate, actionable error instead of a background operation that
    starts and then fails. The frontend also gates the trigger button on connected
    state; this is the server-side backstop.
    """

    def __init__(self, connector: str) -> None:
        super().__init__(f"{connector.title()} is not connected.")
        self.connector = connector


class ConnectorScopeMissingError(DomainError):
    """Raised by an import-route pre-flight when a grant lacks a required scope.

    Deliberately 409 ``CONNECTOR_SCOPE_MISSING``, not the RFC 6750 403
    ``insufficient_scope``: that status describes *the caller's* token being
    short, and here the caller's session is perfectly valid — what is short is
    the third-party grant mixd holds on their behalf. A 403 with a
    ``WWW-Authenticate`` challenge would tell a spec-aware client to
    re-authenticate against mixd, which fixes nothing. This is a precondition on
    the state of the user's connected account, the same class of problem as
    ``ConnectorNotConnectedError``, with the same remedy: re-run connect.
    """

    def __init__(self, connector: str, missing: Iterable[str]) -> None:
        self.connector = connector
        self.missing_scopes = sorted(missing)
        super().__init__(
            f"{connector.title()} needs re-connecting to grant new permissions "
            f"({', '.join(self.missing_scopes)})."
        )


class ConnectorSyncError(DomainError):
    """Raised when pushing a playlist to an external connector (Spotify/Apple
    Music) fails at the API layer.

    The push did not land, so the local link must NOT be marked SYNCED.
    ``SyncPlaylistLinkUseCase``'s ERROR branch catches this and sets
    ``SyncStatus.ERROR``; the CLI prints the failure and the web surfaces it —
    replacing the old swallow that returned a success-shaped result and printed
    "Sync complete" on a failed push. ``connector`` is the service name.
    """

    def __init__(self, connector: str, reason: str) -> None:
        super().__init__(f"{connector} playlist sync failed: {reason}")
        self.connector = connector
        self.reason = reason


class TokenRefreshContendedError(Exception):
    """Timed out waiting for another process's in-flight token refresh.

    Transient by construction: the winner is still mid-POST (or about to
    release the lock), so a later retry either wins the lock or adopts
    the winner's completed refresh. Error classifiers should map this to
    a temporary/retryable category, never a permanent failure.

    Raised by the persistence layer's single-flight refresh guard
    (``token_refresh_lock``); defined here as a pure domain type so error
    classifiers depend on domain, not on the persistence module.
    """

    def __init__(self, service: str) -> None:
        super().__init__(
            f"Timed out waiting for a concurrent {service} token refresh "
            "to finish — transient; retry shortly."
        )


class ScheduleInvariantError(DomainError):
    """Raised when a schedule write violates a DB CHECK constraint.

    The ``schedules`` table's CHECK constraints (the exclusive target arc and the
    hour/minute/day_of_week ranges) live
    only in migration 025, so a write that breaks one surfaces as a raw
    ``IntegrityError`` rather than a friendly error. The repository maps those
    constraints' ``IntegrityError`` to this exception so the API can answer 422
    (a malformed schedule is a validation failure) instead of a 500. ``constraint``
    is the violated constraint name for triage.
    """

    def __init__(self, constraint: str) -> None:
        super().__init__(f"Schedule violates constraint '{constraint}'")
        self.constraint = constraint
