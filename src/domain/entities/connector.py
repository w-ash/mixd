"""Connector domain vocabulary.

Defines *what a music service connector is* in domain terms: the categories
music services fall into, the ways users authenticate with them, the
capabilities any connector can declare, and the pure rule that says whether a
stored sign-in works.

Provider-specific knowledge (OAuth flow assembly, session-key exchange,
refresh semantics, client IDs) lives in ``src/infrastructure/connectors/``.
"""

from collections.abc import Collection, Mapping
from typing import Final, Literal

from attrs import define, field

from .preference import LikesFrom, PreferenceState

type ConnectorCategory = Literal["streaming", "enrichment", "history", "physical"]
"""Taxonomy of music-service kinds, used to group connectors on the UI.

``physical`` — physical-media services (Discogs).
"""

type ConnectorAuthMethod = Literal[
    "oauth", "browser_bridge", "token", "device_code", "none", "coming_soon"
]
"""How a user connects.

``oauth`` — standard OAuth authorization-code flow.
``browser_bridge`` — Apple MusicKit JS bridge (browser-mediated, not OAuth).
``token`` — personal access token pasted by the user.
``device_code`` — OAuth device-code flow.
``none`` — no auth required (public API).
``coming_soon`` — not yet implemented.
"""

CREDENTIAL_AUTH_METHODS: Final[frozenset[ConnectorAuthMethod]] = frozenset({
    "oauth",
    "browser_bridge",
    "token",
    "device_code",
})
"""Auth methods that store a per-user credential and therefore support
disconnect (the web DELETE route and ``mixd connectors disconnect``).
Everything else — public APIs (``none``), ``coming_soon`` stubs — has no
stored credential to remove."""

type ConnectorStatusState = Literal[
    "connected", "disconnected", "needs_reauth", "public_api", "coming_soon"
]
"""UI-facing state of one connector for one user."""

type Capability = Literal[
    "playlist_import",
    "playlist_export",
    "playlist_sync",
    "likes_import",
    "likes_export",
    "history_import_file",
    "history_import_api",
    "track_enrichment",
    "likes_check",
    "album_lookup",
    "song_lookup",
    "playback",
]
"""Stable capability names. Narrowed to a Literal union so a typo like
``"playlist_impot"`` is a compile error in connector configs, route handlers,
Pydantic serialisation, and — via Orval — in the frontend's
``Array.prototype.includes`` calls. Adding a capability touches only this
definition; existing consumers stay exhaustive."""

type ImportMode = Literal["incremental", "full", "file"]
"""How far a play import reads: what is new, the whole history, or an export file
that the user uploads."""

type ImportOption = Literal["since", "until", "limit", "force"]
"""What a play import can be told besides its mode."""


@define(frozen=True, slots=True, kw_only=True)
class LikeTraits:
    """What a like on one service is, for a connector with a likes capability."""

    # What the user says about a song when they like it there. None: mixd reads no
    # likes there, so the ones on record are those that it sent.
    worth: PreferenceState | None = None
    # It takes a like by its own id of the song, not by the names. A song that it
    # has no id for can't be sent.
    by_id: bool = False
    # Its list begins with the like that was set last, and dates each one.
    newest_first: bool = False
    # The lowest rating that mixd likes there, until the user chooses another.
    likes_from: LikesFrom = "yah"


@define(frozen=True, slots=True, kw_only=True)
class PlayPolling:
    """What one poll of a service's recent plays gives.

    A connector declares it when the server decides how often to look for new
    plays, not a schedule of the user.
    """

    # The most plays that one look can show. Older ones are gone.
    window: int
    # The service says when each song was played. Without it, the time of a play is
    # only as good as the gap between two polls.
    dated: bool


type ConnectionState = Literal["usable", "not_connected", "reconnect", "scope_missing"]
"""The one answer to "does this connection work?".

``reconnect`` — the sign-in is dead: the user signs in once more.
``scope_missing`` — the sign-in works, but lacks a permission that one feature
needs. It never describes the connection as a whole.
"""


@define(frozen=True, slots=True, kw_only=True)
class StoredSignIn:
    """What mixd holds of a user's sign-in to a service, without its secrets."""

    account_name: str | None = None
    # The service's own id of the account, which stays when its name changes.
    account_id: str | None = None
    scopes: frozenset[str] = frozenset()
    # A refresh token can still get a new access token.
    renewable: bool = False
    # The service refused the sign-in, so its tokens are gone.
    rejected: bool = False
    # The country of the account's catalog, as the service's addresses write it.
    country: str | None = None
    # When the user has to sign in again, as a Unix timestamp. None: not known,
    # or never.
    ends_at: int | None = None


@define(frozen=True, slots=True, kw_only=True)
class Connection:
    """The verdict on one stored sign-in, for one use of it."""

    state: ConnectionState
    account_name: str | None = None
    # As in ``StoredSignIn``.
    account_id: str | None = None
    # As ``StoredSignIn.ends_at``, while the sign-in still works.
    ends_at: int | None = None
    missing_scopes: frozenset[str] = frozenset()
    # As in ``StoredSignIn``.
    country: str | None = None

    @property
    def usable(self) -> bool:
        return self.state == "usable"


def judge_connection(
    sign_in: StoredSignIn | None, *, needs: Collection[str] = (), now: float
) -> Connection:
    """Say whether a stored sign-in works for a use that needs these scopes.

    Dead is: refused by the service, or past its end with nothing to renew it.
    """
    if sign_in is None:
        return Connection(state="not_connected")
    ended = sign_in.ends_at is not None and sign_in.ends_at <= now
    if sign_in.rejected or (ended and not sign_in.renewable):
        return Connection(
            state="reconnect",
            account_name=sign_in.account_name,
            country=sign_in.country,
        )
    missing = frozenset(needs) - sign_in.scopes
    return Connection(
        state="scope_missing" if missing else "usable",
        account_name=sign_in.account_name,
        account_id=sign_in.account_id,
        ends_at=sign_in.ends_at,
        missing_scopes=missing,
        country=sign_in.country,
    )


@define(frozen=True, slots=True)
class ConnectorStatus:
    """A user's connection to one service, as its card shows it."""

    name: str
    auth_method: ConnectorAuthMethod
    connection: Connection
    # The sign-in works, but some feature needs a permission that it lacks.
    permission_missing: bool = False
    # Short human-readable status suffix, e.g. "1,204 releases" (Discogs
    # collection count). Generic across connectors.
    detail: str | None = None

    @property
    def state(self) -> ConnectorStatusState:
        """The state of the card. A service without a sign-in has a fixed one."""
        if self.auth_method == "coming_soon":
            return "coming_soon"
        if self.auth_method == "none":
            return "public_api"
        match self.connection.state:
            case "not_connected":
                return "disconnected"
            case "reconnect":
                return "needs_reauth"
            case "usable" | "scope_missing":
                return "connected"


@define(frozen=True, slots=True)
class ConnectorDescriptor:
    """Static, user-independent facts about one music service connector.

    The registry's declarative half — everything a caller can know about a
    connector without probing a user's credentials. ``ConnectorStatus`` is
    the per-user runtime counterpart.
    """

    name: str
    display_name: str
    category: ConnectorCategory
    auth_method: ConnectorAuthMethod
    capabilities: frozenset[Capability]
    # What a play import of this service can do, the default first.
    import_modes: tuple[ImportMode, ...] = ()
    import_options: frozenset[ImportOption] = frozenset()
    # None: the service has no likes that mixd can use.
    likes: LikeTraits | None = None
    # None: the user schedules the import of plays, if the service has one.
    play_polling: PlayPolling | None = None
    # It also records what the user plays on other services.
    scrobbles_for_others: bool = False
    # mixd finds a song there by its ISRC alone, so it can't ask for one without.
    needs_isrc: bool = False
    # What a user should know before they use a capability, in one or two sentences.
    capability_notes: Mapping[Capability, str] = field(factory=dict[Capability, str])
    # What a public playlist means there, for a user who can choose to make one. None:
    # mixd makes only private ones.
    public_playlist_note: str | None = None
    # Where the user finds a playlist that has no link.
    playlist_without_link: str | None = None
