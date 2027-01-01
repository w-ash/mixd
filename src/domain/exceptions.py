"""Domain exception types.

Typed exceptions for domain-level error conditions. These replace stringly-typed
ValueError messages so the API layer can map specific exception types to
specific HTTP status codes without parsing error message text.
"""

from collections.abc import Iterable
from typing import Final, Literal
from uuid import UUID


class DomainError(Exception):
    """Base class for domain-level errors."""

    # The name under which a run's history has this error, where a reader acts on it.
    code: str | None = None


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


class PlaylistHasRatingRuleError(DomainError):
    """Raised when a rating rule can't come back, because another one took its place."""

    def __init__(self, playlist_name: str, rating: str) -> None:
        super().__init__(f"'{playlist_name}' has another rating rule now: {rating}")


class ServiceUnavailableError(DomainError):
    """Raised when another service gave no usable answer. A later retry can work.

    It says nothing about the entity that was asked about, so a caller must not
    read it as "no such entity" nor count the entity as looked up.
    """


class RequestNotSentError(ServiceUnavailableError):
    """A request never reached the service, so it did nothing there."""


class RequestTurnedAwayError(ServiceUnavailableError):
    """A service turned a request from mixd away, and did nothing with it.

    With ``retry_after_seconds`` it took too many, and no request goes there before
    they have passed.
    """

    def __init__(self, label: str, *, retry_after_seconds: int | None = None) -> None:
        super().__init__(f"{label} takes no requests from mixd right now.")
        self.retry_after_seconds = retry_after_seconds


class PlaybackRefusedError(DomainError):
    """A service won't tell what plays, or won't take a command for the device.

    It doesn't say why: the device, the account and mixd's own access all look alike.
    """


class NoActiveDeviceError(DomainError):
    """The service has no device of the user that could take a command."""


_ADDRESS_REFUSALS: Final = {
    "INVALID_EMAIL": "That isn't an email address.",
    "ADDRESS_UNCHANGED": "That is this account's address already.",
    "ADDRESS_NOT_ALLOWED": "That address isn't allowed into this mixd.",
    "ADDRESS_TAKEN": "That address already has an account.",
    "ADDRESS_CHANGED": "This account's address has changed in the meantime.",
    "INVALID_OTP": "That isn't the code for the new address.",
    "INVALID_CURRENT_OTP": "That isn't the code for the current address.",
    "OTP_EXPIRED": "That code has expired.",
    "TOO_MANY_ATTEMPTS": "That was too many wrong codes, so this one no longer works.",
    "INVALID_PASSWORD": "That isn't this account's password.",
}


class AddressChangeRefusedError(DomainError):
    """Raised when an account keeps its address. ``code`` says why.

    A reason that the sign-in service gives too has the service's own code.
    """

    def __init__(self, code: str) -> None:
        super().__init__(_ADDRESS_REFUSALS[code])
        self.code = code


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


class SyncAlreadyRunningError(DomainError):
    """The sync that the user asked for runs already, perhaps in the background."""

    def __init__(self, label: str) -> None:
        super().__init__(
            f"mixd is syncing {label} right now. You can sync again when it is done."
        )


class SongsNotShownYetError(DomainError):
    """A service shows fewer songs than mixd put into the playlist a moment ago."""

    def __init__(self, label: str, playlist: str, *, shown: int, sent: int) -> None:
        super().__init__(
            f"{label} doesn't show all songs of '{playlist}' yet: {shown} of {sent}. "
            "mixd keeps its own copy as it is. Try again in a few minutes."
        )


class PlaylistBusyError(DomainError):
    """Another run holds a service's playlist, and didn't give it back in time."""

    def __init__(self) -> None:
        super().__init__(
            "Another run is writing to this playlist. Try again when it is done."
        )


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


class ConnectorActionRequiredError(DomainError):
    """A service refused, and a retry can't help before somebody acts.

    A running import re-raises these instead of reporting a failed import, so
    that the user reads what to do.
    """

    def __init__(self, service: str, message: str) -> None:
        super().__init__(message)
        self.service = service


type SignInProblem = Literal["not_connected", "reconnect", "scope_missing"]


class ConnectorAuthRequiredError(ConnectorActionRequiredError):
    """The user has to sign in to a service, once more or for the first time.

    ``reason`` is the verdict of ``judge_connection``. The API answers 409: the
    caller's own session is fine, so a 401 or 403 would send a client to sign in
    to mixd, which fixes nothing. ``label`` is the service's display name.
    """

    def __init__(
        self,
        service: str,
        reason: SignInProblem = "reconnect",
        *,
        label: str | None = None,
        missing_scopes: Iterable[str] = (),
    ) -> None:
        self.reason: SignInProblem = reason
        self.missing_scopes = sorted(missing_scopes)
        label = label or service
        super().__init__(
            service,
            {
                "not_connected": f"{label} is not connected. Connect it in "
                "Settings → Integrations.",
                "reconnect": f"Your {label} sign-in no longer works. Reconnect "
                "it in Settings → Integrations.",
                "scope_missing": f"{label} needs a new permission for this. "
                "Reconnect it in Settings → Integrations.",
            }[reason],
        )


class ConnectorQuotaExhaustedError(ConnectorActionRequiredError):
    """A service's request quota is used up for this mixd server.

    Not ordinary rate limiting: the quota is shared by all users of the server,
    and it doesn't come back after a ``Retry-After`` (PDR-003). There is nothing
    that the user can sign in to.
    """

    def __init__(self, service: str, *, label: str | None = None) -> None:
        super().__init__(
            service,
            f"This server has used up its {label or service} requests for now. "
            "Try again later.",
        )


class ConnectorInstanceError(ConnectorActionRequiredError):
    """A service refused mixd's own app credentials, not the user's sign-in.

    Only the person who runs the server can fix it.
    """

    def __init__(self, service: str, *, label: str | None = None) -> None:
        super().__init__(
            service,
            f"{label or service} refused this server's own credentials. "
            "The person who runs it has to check them.",
        )


class InvalidConnectorTokenError(DomainError):
    """A pasted access token failed its live check. It is not stored."""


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


class PlaylistNotEditableError(DomainError):
    """A service takes new songs, but has no way to remove, move or rename."""

    def __init__(self, label: str) -> None:
        super().__init__(
            f"{label} can take new songs, but mixd can't keep a playlist there equal "
            "to this one."
        )


class TooManyNewSongsError(DomainError):
    """A workflow step would add more songs than it may to a service that keeps them.

    Nothing was written. Only the user could take the songs out again, by hand.
    """

    code: str | None = "TOO_MANY_NEW_SONGS"

    def __init__(self, label: str, songs: int, most: int) -> None:
        super().__init__(
            f"This step would add {songs} new songs to {label}, and mixd can't remove "
            f"them there again. It may add {most}, so nothing was added. To allow "
            "more, raise “Most new songs” in the step."
        )


class PlaylistMayExistError(DomainError):
    """A service gave no answer to the request to create a playlist.

    It can have worked. mixd doesn't ask again, because a second playlist is worse
    than an error.
    """

    def __init__(self, label: str) -> None:
        super().__init__(
            f"{label} gave no answer. The playlist may be there, so look before you "
            "run this again."
        )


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
