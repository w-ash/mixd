# Vulture whitelist — false positives from framework patterns.
# Run: uv run vulture  (paths configured in pyproject.toml)
#
# ignore_decorators in pyproject.toml covers: @router.*, @app.command,
# @app.callback, @app.exception_handler, @task, @flow, @field_validator,
# @model_validator, @computed_field.
#
# ignore_names in pyproject.toml covers: model_config, revision,
# down_revision, branch_labels, depends_on, upgrade, downgrade,
# do_GET, log_message.

# --- SQLAlchemy (declarative conventions) ---
type_annotation_map  # DeclarativeBase class attribute, read by SQLAlchemy internals

# --- Pydantic / TypedDict model fields (serialization, not direct attribute access) ---
severity  # Pydantic field on WorkflowValidationErrorSchema
required_config  # Pydantic field on NodeTypeInfoSchema
optional_config  # Pydantic field on NodeTypeInfoSchema
connector_links  # @computed_field on PlaylistDetailSchema
connector_names  # @computed_field on TrackDetailSchema
last_synced_at  # Pydantic ConnectorMetadataSchema field
issue_count  # Pydantic field on OperationRunSummarySchema (audit-log list)
retryable  # Pydantic field on OperationRun schemas — read by the frontend retry UI
theme_mode  # UserSettingsResponse / UserSettingsPatch Pydantic fields
iat  # JWTClaims TypedDict
release_name  # ListenBrainz SpotifyIdLookupQuery/Result wire field — rows pair with queries positionally, so it is sent and echoed, never read
iss  # JWTClaims TypedDict
aud  # JWTClaims TypedDict
capabilities  # ConnectorConfig TypedDict + ConnectorMetadataSchema
status_fn  # ConnectorConfig TypedDict — registry lookup by key

# --- Rich renderable protocol ---
render  # Rich __rich_console__ / render protocol

# --- httpx Auth protocol (called by httpx during request flow) ---
async_auth_flow  # @override of httpx.Auth.async_auth_flow

# --- FastAPI app-level registrations (not covered by @router.*) ---
run_server  # CLI entry point for uvicorn
main  # Typer entrypoint (registered via project.scripts, not @app.command)

# --- attrs field declarations (used by framework, not direct reference) ---
total_files  # attrs field on BatchImportResult
last_modified  # attrs field
include_track_metadata  # attrs field
source_count  # attrs field on Track
source_playlist_name  # attrs field on Track
incognito_excluded  # attrs field on ImportResult
unique_tracks_processed  # attrs field on ImportResult
spotify_enhanced_count  # attrs field on ImportResult
accepted_plays  # attrs field on ImportResult
duration_excluded  # attrs field on ImportResult
first_played_dates  # attrs field
period_plays  # attrs field
dependencies  # attrs field on connector protocol
last_event_time  # attrs field on ProgressCoordinator
lastfm_album_mbid  # attrs field in connector conversion
lastfm_artist_mbid  # attrs field in connector conversion
attribute_name  # attrs field on probabilistic matcher
image_url  # attrs field on ConnectorPlaylistInfo + Pydantic ConnectorPlaylistSchema
current_assignments  # attrs field + Pydantic ConnectorPlaylistSchema

# --- Protocol/interface methods (implementations called at runtime) ---
save_node_record  # WorkflowRunRepositoryProtocol
get_latest_run_for_workflow  # WorkflowRunRepositoryProtocol
delete_versions_for_workflow  # WorkflowVersionRepositoryProtocol
get_connector_metadata  # ConnectorRepositoryProtocol
error_classifier  # BaseAPIConnector property — Protocol contract
enrich_track_with_lastfm_metadata  # LastFMOperations — called by connector

# --- Parked decisions (v0.8.17 closeout, 2026-07-02) — see fable-sweep/README.md Deferred ---
added_at_dates  # Track metadata key: reader (sort_by_date) has no production writer; wire-or-delete decision pending

# --- v0.9.x agent parity: classification API consumed outside src/ (parity test + matrix generator + v0.9.3 MCP) ---
BLACKLISTED_USE_CASES  # registry parity bucket — used by test_registry_parity + generate_capability_matrix
MECHANICALLY_EXCLUDED_USE_CASES  # registry parity bucket
INTERNAL_USE_CASES  # registry parity bucket
NOT_YET_COVERED  # empty as of v0.9.1; the parity tripwire test asserts it stays empty

# --- v0.9.0 chat: voice-protocol attrs fields (rendered dynamically into the prompt) ---
voice_examples  # Voice attrs field rendered into the system prompt via the voice registry
rules  # Voice attrs field rendered into the system prompt

# --- v0.9.5 remote MCP OAuth AS: SDK-protocol methods dispatched structurally, not by name ---
# The mcp SDK's OAuthAuthorizationServerProvider Protocol + TokenVerifier Protocol are
# invoked by the SDK's own handlers (AuthorizationHandler, TokenHandler, BearerAuthBackend),
# so vulture can't see the call sites. Integration tests exercise all of them end-to-end.
register_client  # MixdOAuthProvider — DCR path, called by RegistrationHandler
authorize  # MixdOAuthProvider — called by AuthorizationHandler
exchange_authorization_code  # MixdOAuthProvider — called by TokenHandler
exchange_refresh_token  # MixdOAuthProvider — called by TokenHandler
load_access_token  # MixdOAuthProvider — Protocol member
revoke_token  # MixdOAuthProvider — Protocol member
exchange_identity_assertion  # MixdOAuthProvider — Protocol member (unsupported grant)
verify_token  # MixdTokenVerifier — called by the SDK BearerAuthBackend
token_endpoint_auth_methods_supported  # OAuthMetadata field overridden for CIMD/"none"
client_id_metadata_document_supported  # OAuthMetadata field — Anthropic clients key CIMD on it
authorization_response_iss_parameter_supported  # OAuthMetadata field — RFC 9207
ip  # _PinnedTarget field — the validated public IP the CIMD fetch connects to
jti  # MCP access-token claim (JWT id)

# --- Test-only isolation helpers (vulture excludes tests/, so it can't see the callers) ---
reset_run_activity  # src/application/services/run_activity.py — used by 3 test modules
reset_schedule_signal  # src/application/services/schedule_signal.py — used by test_schedules.py
reset_play_refresh_flight  # src/application/services/play_freshness.py — test isolation

# --- v0.10.2 identity ledger: read surfaces without an in-src caller yet ---
# Both are consumed only from outside vulture's paths (tests/) — declared substrate
# the milestone deliberately shipped without a writer. Deleting them would force a
# migration when the deferred v0.14.0 Manual Mapping UI consumer lands.
# (`unreject` left this list at v0.10.3: `mixd tracks unreject` is now a real in-src
# caller, so the script that was its only consumer — scripts/unreject_mapping_candidate.py
# — was deleted rather than kept as a second, redundant caller.)
get_supersession_chain  # mapping history walk — tests + the v0.14.0 Manual Mapping UI
events_for_mapping  # "why does my library believe this" reader — tests + v0.14.0 UI

# --- v0.10.2.13 import-queue view: response fields read only by the web client ---
# Both are set in src/ and serialized out by `ImportQueueResponse.model_validate(...,
# from_attributes=True)`; their only readers are in web/src/lib/import-queue.ts, which
# vulture cannot see. They are load-bearing there — `size_bytes` weights the "time left"
# estimate and `settled_at` is half of every per-file duration. Deleting either would
# silently blank the queue view.
size_bytes  # QueueEntry + ImportQueueEntrySchema — per-file bytes, weights the estimate
settled_at  # QueueEntry + ImportQueueEntrySchema — per-file duration, batch-rate input

# --- v0.10.3: ResolutionMetrics keys reached only through string constants ---
# All four are written by the Spotify resolver's _assemble_metrics and read in
# play_import_orchestrator via `combined_metrics[key]`, where `key` comes from
# _RUN_METRIC_KEYS / _RESOLUTION_METRIC_TABLE. They were visible to vulture
# only by accident: _combine_phase_results used to bind one local per metric,
# and v0.10.3 replaced those hand-written blocks with a single table-driven
# loop — the DRY fix that stopped a counter reaching the run record at all.
# Whitelisting is the honest trade: the alternative is reinstating four dead
# locals purely so a tool can see a name it cannot resolve through a str key.
fallback_resolved  # ResolutionMetrics — read via _RESOLUTION_METRIC_TABLE
redirect_resolved  # ResolutionMetrics — read via _RESOLUTION_METRIC_TABLE
dead_ids_unresolved  # ResolutionMetrics — read via _RESOLUTION_METRIC_TABLE
isrc_suspect_deferred  # ResolutionMetrics — read via _RESOLUTION_METRIC_TABLE

# --- v0.10.3.4: the sse-starlette shutdown bridge ---
# `AppStatus.should_exit` is sse-starlette's own module-global flag, and setting it is
# the library's documented substitute for the shutdown detection our signal handler
# displaces (it hunts for uvicorn's Server via `signal.getsignal(SIGTERM).__self__`,
# which returns asyncio's trampoline once we install). vulture sees a write to a
# third-party class attribute with no reader in src/ — the reader is inside the
# library's own stream loop. Whitelisting is the honest fix; the alternative is an
# artificial Python reader for a flag we do not own.
should_exit  # sse_starlette.sse.AppStatus — read by the library's stream loop

# --- v0.11.1 Discogs (+ the Apple Music names a vulture bump surfaced) ---
# httpx2.Auth sync hook: both connectors' auth strategies @override auth_flow,
# and httpx2 dispatches it internally — same story as async_auth_flow above.
auth_flow  # DiscogsTokenAuth + AppleMusicDeveloperAuth — dispatched by httpx2
get_song_equivalents  # AppleMusicAPIClient — ISRC-equivalence read; test-covered matching substrate
# Client reads shipped ahead of their consumer: the v0.13.1 import-with-matching
# milestone walks the collection and reads catalog detail. All are exercised by
# transport-boundary tests (tests/ is outside vulture's paths).
get_all_collection_releases  # DiscogsAPIClient — ceiling-bounded collection walk
get_release  # DiscogsAPIClient — full release detail
get_master  # DiscogsAPIClient — master (version grouping) detail
make_discogs_image_client  # separate i.discogs.com bucket — artwork fetches must not feed the API pacer
reset_discogs_queue  # test-only isolation hook — pacer queue reset between event loops
# Discogs boundary-model fields (discogs/models.py): declared from the live
# 2026-08-22 probe so validation matches the wire. Several are read only via
# model_dump() (the snapshot's JSON seam) or by tests — no attribute access
# in src/ for vulture to see. They are the validated contract, not dead code.
urls  # DiscogsPagination — next-page marker
anv  # DiscogsArtist — credited name variation (read via model_dump)
catno  # DiscogsLabel — catalog number
labels  # DiscogsBasicInformation / DiscogsRelease — label credits
instance_id  # DiscogsCollectionRelease — identifies THIS copy in the collection
basic_information  # DiscogsCollectionRelease — display block (read via model_dump)
genres  # DiscogsRelease — genre tags
styles  # DiscogsRelease — style tags
main_release  # DiscogsMaster — canonical release id

# --- v0.11.3 Tidal OAS boundary models (tidal/oas_models.py) ---
# PROVISIONAL shapes derived from the vendored, SHA-pinned tidal-api-oas.json,
# written ahead of their consumers: the T3+ client/resolver imports them, and
# today they are exercised only by tests (outside vulture's paths). They are
# the validated wire contract, not dead code.
TIDAL_OAS_SHA256  # oas_models — spec pin, asserted by test_oas_pin.py
self_url  # CursorLinks — JSON:API "self" link (aliased; "self" is not a valid field name)
pointer  # TidalErrorSource — JSON Pointer into the failing request document
parameter  # TidalErrorSource — offending query parameter name
TidalErrorDocument  # JSON:API error body (error classifier detail)

# --- v0.11.3 T9: Tidal conservative resolution (successor seam) ---
# The shared per-connector dead-id consult protocol. Its method
# (resolve_successors) is implemented and exercised by TidalInwardResolver;
# the class NAME has no src callsite yet because conformance is structural
# (runtime_checkable Protocol, asserted by tests, which vulture excludes)
# and the consult-side consumer is the v0.13.0 re-resolution drain.
SuccessorHook  # _shared/successor_resolution.py — dead-id successor consult protocol

# --- v0.12.2 albums: domain fields ahead of their tables ---
# ``domain/entities/album.py`` lands before the album schema and repositories that
# read these fields. Each name leaves this list when the album mappers read it.
album_type  # Album — release-group primary type
secondary_types  # Album — release-group secondary types
release_group_mbid  # Album — identity reference
connector_album_identifier  # ConnectorAlbum — the service's edition id
family_identifier  # ConnectorAlbum — release-group MBID or Discogs master id
barcode  # ConnectorAlbum — edition barcode
connector_album_id  # AlbumMapping — the connector end of the mapping

# --- v0.11.4: names whose only references vulture cannot see ---
# Both are load-bearing and neither is reachable by static reference from src/.
# ``resolved_track`` became visible here when the play resolvers' shared loop
# moved to ``_shared/connector_play_resolver.py``: the local variable that
# happened to share the name is gone, leaving the relationship addressed only by
# the ``back_populates`` string on the other side.
resolved_track  # DBConnectorPlay relationship — paired via back_populates="resolved_track"
self_managed  # SyncTargetSchema field — serialized to /sync/targets, read by Sync.tsx

# --- 2026-08 connectors quality sweep ---
# metric_freshness_hours is a ConnectorConfig TypedDict key read only via
# config.get("metric_freshness_hours") in discovery.py — a string reference
# vulture cannot see. redirect_resolved_ids is the healing observability seam
# asserted by tests/integration/characterization/test_healing_and_promotion.py.
metric_freshness_hours  # ConnectorConfig key — read by string in discovery.py
cross_discovery_factory  # ConnectorConfig key — read by string in lastfm/factory.py
play_service_name  # ConnectorConfig key — read by string in play_import_registry.py
play_importer_factories  # ConnectorConfig key — read by string in play_import_registry.py
play_resolver_factory  # ConnectorConfig key — read by string in play_import_registry.py
supports_play_polling  # ConnectorConfig key — read by string in routes/connectors.py
redirect_resolved_ids  # SpotifyInwardResolver property — test-asserted seam
fallback_resolved_ids  # SpotifyInwardResolver property — test-asserted seam
track_url  # ConnectorConfig TypedDict — read by key in _shared/external_urls
playlist_url  # ConnectorConfig TypedDict — read by key in _shared/external_urls
validate_token  # ConnectorConfig TypedDict — read by key in routes/connectors
external_url  # Pydantic ConnectorMappingSchema field — the web's "open on <service>" link
accepted_at  # Pydantic field on SseRunAcceptedEvent — SSE wire field, never read in Python
