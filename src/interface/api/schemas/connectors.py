"""Pydantic v2 schemas for connector status endpoints."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from pydantic.config import JsonDict

from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.domain.entities.connector import (
    Capability,
    ConnectorAuthError,
    ConnectorAuthMethod,
    ConnectorCategory,
    ConnectorStatusState,
)
from src.domain.entities.playlist_assignment import AssignmentActionType


def _list_registered_names(schema: JsonDict) -> None:
    """Make the registered connectors the enum of a name in the API schema."""
    descriptors = default_connector_catalog().list_descriptors()
    schema["enum"] = list[JsonValue](sorted(d.name for d in descriptors))


class ConnectorMetadataSchema(BaseModel):
    """Descriptor for a registered music service connector.

    Carries identity, category, authentication method, runtime status, and
    the capability set — everything the frontend needs to render a connector
    generically. The ``status`` field is backend-computed from ``connected``
    + ``token_expires_at`` + ``auth_method`` so the frontend renders a single
    enum instead of recomputing the state client-side.
    """

    model_config = ConfigDict(from_attributes=True)

    name: str = Field(json_schema_extra=_list_registered_names)
    display_name: str
    category: ConnectorCategory
    auth_method: ConnectorAuthMethod
    status: ConnectorStatusState
    connected: bool
    account_name: str | None = None
    token_expires_at: int | None = None
    capabilities: list[Capability]
    # Server-observed auth failure code. Populated only when the probe
    # detected an unusable credential; ``None`` otherwise.
    auth_error: ConnectorAuthError | None = None
    # Most recent successful per-service sync across all entity types, sourced
    # from ``DBSyncCheckpoint``. Lets the UI render contextual status like
    # "Synced 2h ago" instead of a bare connected indicator.
    last_synced_at: datetime | None = None
    # Short human-readable status suffix from the connector's probe, e.g.
    # "1,204 releases" (Discogs collection count). ``None`` when the
    # connector has nothing extra to report.
    detail: str | None = None


class ConnectorTokenRequest(BaseModel):
    """Body for ``PUT /connectors/{service}/token`` — a BYO personal access token.

    Write-only: the token is validated live, stored encrypted, and never
    returned in any response.
    """

    # Real Discogs personal access tokens are ~40 chars; 512 bounds hostile
    # payloads without ever rejecting a genuine token. Oversize input fails
    # request validation, whose handler strips the echoed value (middleware).
    token: str = Field(min_length=1, max_length=512)


class ActiveAssignmentSchema(BaseModel):
    """One active assignment on a connector playlist row."""

    model_config = ConfigDict(from_attributes=True)

    assignment_id: UUID
    action_type: AssignmentActionType
    action_value: str


class ConnectorPlaylistBrowseSchema(BaseModel):
    """One playlist row in the connector browser dialog.

    Mirrors ``ConnectorPlaylistView`` from the use case layer — the UI reads
    this shape directly; the API wraps the list in ``ConnectorPlaylistBrowseResponse``.
    """

    model_config = ConfigDict(from_attributes=True)

    connector_playlist_identifier: str
    connector_playlist_db_id: UUID
    name: str
    description: str | None
    owner: str | None
    image_url: str | None
    track_count: int
    snapshot_id: str | None
    collaborative: bool
    is_public: bool
    import_status: Literal["not_imported", "imported"]
    current_assignments: list[ActiveAssignmentSchema]
    # False: not seen in the user's account, and ``name`` is only the provider's
    # identifier. Applying an assignment asks the provider again.
    accessible: bool


class ConnectorPlaylistBrowseResponse(BaseModel):
    """Full payload for GET /connectors/{service}/playlists.

    ``from_cache=True`` means the response was served from DBConnectorPlaylist
    without hitting the upstream connector; the refresh button in the UI
    sets ``force_refresh=true`` to force the cache miss.
    """

    data: list[ConnectorPlaylistBrowseSchema]
    from_cache: bool
    fetched_at: datetime


class ImportConnectorPlaylistsRequest(BaseModel):
    """Body for POST /connectors/{service}/playlists/import.

    Each ID is a provider-native playlist ID (not a Mixd UUID). The whole
    batch shares one ``sync_direction`` — per-playlist direction overrides
    can be added later if a workflow demands it.

    The endpoint returns ``OperationStartedResponse``; per-playlist outcomes
    (succeeded / skipped_unchanged / failed with track counts and failure
    messages) stream as SSE sub-operation events on
    ``GET /api/v1/operations/{operation_id}/progress``.
    """

    connector_playlist_identifiers: list[str] = Field(min_length=1)
    sync_direction: Literal["pull", "push"]


class PlayPollingRequest(BaseModel):
    """Turn a connector's adaptive play polling on or off.

    Distinct from the generic schedule upsert: this target's cadence is managed
    for the user (the poller rewrites its own interval after each poll), so the
    only thing a client may set is whether it runs at all.
    """

    enabled: bool


class PlayPollingResponse(BaseModel):
    """Current polling state for a connector's play channel."""

    enabled: bool
    # Null when polling has never been enabled — the client renders "off"
    # rather than inventing a cadence it cannot know.
    interval_minutes: int | None = None
    next_run_at: datetime | None = None
