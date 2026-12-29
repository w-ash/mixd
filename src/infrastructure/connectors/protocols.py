"""Connector configuration TypedDict.

Wires Python factories, FastAPI request plumbing, and credential storage
to the domain vocabulary (``src.domain.entities.connector``).
"""

from collections.abc import Awaitable, Callable, Mapping
from datetime import timedelta
from typing import TYPE_CHECKING, NotRequired, TypedDict

from attrs import Factory, define

from src.domain.entities.album import ConnectorAlbum
from src.domain.entities.connector import (
    Capability,
    ConnectorAuthMethod,
    ConnectorCategory,
    ImportMode,
    ImportOption,
    LikeTraits,
    PlayPolling,
    StoredSignIn,
)
from src.domain.entities.shared import JsonValue
from src.domain.matching.protocols import CrossDiscoveryProvider, MatchProvider
from src.domain.repositories.play import (
    PlayImporterProtocol,
    PlayResolverProtocol,
)
from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    TokenStorage,
)

if TYPE_CHECKING:
    # fastapi (~160ms import) is used only in annotations here; the guard
    # keeps it out of the CLI's connector import path.
    from fastapi import Request

# Factory the route handler passes to connector ``build_auth_url`` callables.
# Matches the signature of ``src.interface.api.routes.auth._create_state``:
# ``(user_id, service, *, code_verifier=None) -> state_token``.
CreateStateFn = Callable[..., Awaitable[str]]

# Signature of each connector's ``build_auth_url`` entry point.
# Returns the external provider's authorization URL; the frontend redirects to it.
BuildAuthUrlFn = Callable[[str, "Request", CreateStateFn], Awaitable[str]]

# Zero-arg builders, mirroring ``factory``: any heavy imports stay inside the
# callable so declaring one adds no import-time weight.
type PlayImporterFactory = Callable[[], PlayImporterProtocol]
type PlayResolverFactory = Callable[[], PlayResolverProtocol]
type CrossDiscoveryFactory = Callable[[], CrossDiscoveryProvider]
# Takes what the connector's own ``factory`` builds, so both share its HTTP pool.
type MatchingProviderFactory = Callable[[object], MatchProvider]

# Canonical public web page for one of the connector's entities, built from the
# identifier mixd stores for it. Returns None when that particular id does not
# address a page; a connector whose ids never do (Last.fm's ``artist::title``
# composites, Apple's storefront-scoped catalog ids) declares no hook at all.
type ExternalUrlFn = Callable[[str], str | None]
# The album twin takes the record: a MusicBrainz id alone does not say whether
# it names a release or a release group, and each has its own page.
type AlbumUrlFn = Callable[[ConnectorAlbum], str | None]
# So does the playlist's: its id, and what its adapter stored in ``raw_metadata``.
type PlaylistUrlFn = Callable[[str, Mapping[str, JsonValue]], str | None]


@define(frozen=True, slots=True)
class MetricSpec:
    """One metric a connector declares: where it comes from and how to name it.

    ``field`` is the key the metric arrives under in the connector's metadata
    payload; ``label`` and ``description`` are the human-facing strings the
    metric registry serves to UI surfaces.
    """

    field: str
    label: str
    description: str = ""


@define(frozen=True, slots=True, kw_only=True)
class SignInRules:
    """What a connector declares about its users' sign-ins, where it differs."""

    # The permissions that a capability needs. One that needs none is left out.
    scopes: Mapping[Capability, frozenset[str]] = Factory(
        dict[Capability, frozenset[str]]
    )
    # How long a sign-in that can be renewed lasts, where the service says so.
    lifetime: timedelta | None = None
    # Stands in for a user who has not signed in, from the server's settings.
    from_settings: Callable[[str], StoredSignIn | None] | None = None
    # Brings the stored sign-in up to date before its card is shown.
    refresh: Callable[[str, TokenStorage], Awaitable[None]] | None = None
    # The ``extra_data`` key of the country whose catalog the account uses.
    country_key: str | None = None
    # The ``extra_data`` key and the noun of the count that the card shows.
    cached_count: tuple[str, str] | None = None


class ConnectorConfig(TypedDict):
    """Declarative registry entry for a music service connector.

    The API layer serializes the runtime result of a registry lookup into a
    ``ConnectorMetadataSchema`` payload so the frontend can render connectors
    generically. ``factory`` and ``build_auth_url`` are the pieces of real
    connector-specific code — everything else is
    declarative metadata. ``metrics`` (metric name → ``MetricSpec``) and the
    optional ``metric_freshness_hours`` feed the metric registry: connector
    discovery registers them via ``register_metrics``.

    Play wiring is config-declared so a new connector's channels need no
    edits outside its package. ``play_importer_factories`` has one entry for each
    ``ImportMode`` that the service takes, the default first, and
    ``import_options`` names what else an API import can be told. The
    factories and ``play_resolver_factory`` feed the ``PlayImportServiceRegistry`` lookup. ``cross_discovery_factory``
    marks the connector as a cross-discovery source other connectors resolve
    through discovery instead of a concrete import.
    ``play_polling`` says what a poll of the recent plays gives. With it the
    server decides when to import them (``play_poll_policy``), without it the
    user does. ``scrobbles_for_others`` marks a service that also records what
    the user plays elsewhere, so a missed poll there is not a lost play.

    ``matching_provider_factory`` builds what finds a library song on the service,
    and ``needs_isrc`` says that it finds one by its ISRC alone.
    ``likes`` says what a like there is, for a connector with a likes capability.

    ``capability_notes`` says what is particular about the service when a user
    uses a capability, for the card and the assistant.

    ``sign_in`` says what is particular about the users' sign-ins.

    ``track_url``, ``artist_url`` and ``album_url`` turn a
    stored identifier into the connector's own web page for that entity, so
    every surface that offers an "open on <service>" link reads one
    declaration instead of a switch of its own. ``artist_address`` is the address
    under which MusicBrainz lists an artist of the service, which can be another one
    than its page. A ``*`` in it stands for a part that the id doesn't tell, such as a
    country. In ``track_url`` and ``playlist_url`` it is the country of the user's
    account. ``playlist_url`` opens a playlist, for others too; ``playlist_without_link``
    says where the user finds one that has no address. ``public_playlist_note`` says
    what a public playlist means there, and offers the user the choice to make one.
    ``validate_token`` is the live validator for a BYO credential: it
    proves the secret before it is stored, and declaring it is what makes a
    ``token`` connector reachable from ``PUT /connectors/{service}/token``.
    """

    factory: Callable[[], object]
    metrics: dict[str, MetricSpec]
    metric_freshness_hours: NotRequired[float]
    display_name: str
    category: ConnectorCategory
    auth_method: ConnectorAuthMethod
    capabilities: frozenset[Capability]
    capability_notes: NotRequired[Mapping[Capability, str]]
    likes: NotRequired[LikeTraits]
    matching_provider_factory: NotRequired[MatchingProviderFactory]
    needs_isrc: NotRequired[bool]
    build_auth_url: BuildAuthUrlFn | None
    play_importer_factories: NotRequired[Mapping[ImportMode, PlayImporterFactory]]
    import_options: NotRequired[frozenset[ImportOption]]
    play_resolver_factory: NotRequired[PlayResolverFactory]
    cross_discovery_factory: NotRequired[CrossDiscoveryFactory]
    play_polling: NotRequired[PlayPolling]
    scrobbles_for_others: NotRequired[bool]
    sign_in: NotRequired[SignInRules]
    track_url: NotRequired[ExternalUrlFn]
    artist_url: NotRequired[ExternalUrlFn]
    artist_address: NotRequired[ExternalUrlFn]
    album_url: NotRequired[AlbumUrlFn]
    playlist_url: NotRequired[PlaylistUrlFn]
    playlist_without_link: NotRequired[str]
    public_playlist_note: NotRequired[str]
    validate_token: NotRequired[Callable[[str], Awaitable[StoredToken]]]
