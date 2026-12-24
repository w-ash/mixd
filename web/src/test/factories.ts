/**
 * Shared test data factories for frontend component tests.
 *
 * Each factory returns a valid schema object with sensible defaults.
 * Pass an overrides object to customise individual fields.
 */

import type {
  ConnectorMetadataSchema,
  ConnectorPlaylistBrowseSchema,
  LibraryTrackSchema,
  OperationRunSummarySchema,
  PlaylistDetailSchema,
  PlaylistEntrySchema,
  PlaylistSummarySchema,
} from "#/api/generated/model";
// The generated model barrel does not re-export these schemas, so they come
// straight from their generated modules.
import type { AlbumDetailSchema } from "#/api/generated/model/albumDetailSchema";
import type { AlbumSummarySchema } from "#/api/generated/model/albumSummarySchema";
import type { AlbumTrackSchema } from "#/api/generated/model/albumTrackSchema";
import type { ArtistSummarySchema } from "#/api/generated/model/artistSummarySchema";
import { connectorBrand } from "#/lib/connector-brand";

import { expiredAt, statusStateFor } from "./status-matrix";

export function makeConnectorPlaylistBrowse(
  overrides: Partial<ConnectorPlaylistBrowseSchema> = {},
): ConnectorPlaylistBrowseSchema {
  const suffix = overrides.connector_playlist_identifier ?? "sp1";
  return {
    connector_playlist_identifier: suffix,
    connector_playlist_db_id: `019da92c-0000-74aa-9a86-0000000000${suffix.replace(/\D/g, "").padStart(2, "0").slice(-2)}`,
    name: "Test Playlist",
    description: null,
    owner: "me",
    image_url: null,
    track_count: 100,
    snapshot_id: `snap-${suffix}`,
    collaborative: false,
    is_public: true,
    import_status: "not_imported",
    current_assignments: [],
    accessible: true,
    ...overrides,
  };
}

/** Capability / category / auth-method defaults tuned per connector so tests
 *  don't have to hand-code common shapes. ``display_name`` is sourced from
 *  ``connectorBrand`` so tests share one source of truth with the UI. */
const connectorDefaults: Record<
  string,
  Pick<ConnectorMetadataSchema, "category" | "auth_method" | "capabilities">
> = {
  spotify: {
    category: "streaming",
    auth_method: "oauth",
    capabilities: [
      "history_import_api",
      "history_import_file",
      "likes_import",
      "playlist_import",
      "playlist_sync",
      "track_enrichment",
    ],
  },
  lastfm: {
    category: "history",
    auth_method: "oauth",
    capabilities: ["history_import_api", "love_tracks", "track_enrichment"],
  },
  musicbrainz: {
    category: "enrichment",
    auth_method: "none",
    capabilities: ["track_enrichment"],
  },
  apple_music: {
    category: "streaming",
    auth_method: "browser_bridge",
    capabilities: ["history_import_api"],
  },
  discogs: {
    category: "physical",
    auth_method: "token",
    capabilities: [],
  },
  tidal: {
    // Mirrors the backend registration (tidal/connector.py): capabilities
    // is frozenset() — the v0.11.3 snapshot writes no canonical data, and
    // the existing capability literals are all canonical-data capabilities.
    category: "streaming",
    auth_method: "oauth",
    capabilities: [],
  },
};

export function makeConnectorMetadata(
  overrides: Partial<ConnectorMetadataSchema> & { name: string },
): ConnectorMetadataSchema {
  const d = connectorDefaults[overrides.name] ?? {
    category: "enrichment" as const,
    auth_method: "none" as const,
    capabilities: [],
  };
  const display_name = connectorBrand[overrides.name]?.label ?? overrides.name;
  const connected = overrides.connected ?? false;
  // Read, not re-implemented: a test that omits ``status`` still has to land in
  // the right RowAction branch, and a hand-written copy of the backend rule
  // drifts green — the factory keeps passing while the real UI goes wrong.
  const defaultStatus = statusStateFor({
    auth_method: d.auth_method,
    auth_error: overrides.auth_error ?? null,
    connected,
    expired: expiredAt(overrides.token_expires_at ?? null),
  });
  return {
    display_name,
    category: d.category,
    auth_method: d.auth_method,
    capabilities: d.capabilities,
    status: defaultStatus,
    connected,
    account_name: null,
    token_expires_at: null,
    detail: null,
    ...overrides,
  };
}

export function makePlaylistSummary(
  overrides: Partial<PlaylistSummarySchema> = {},
): PlaylistSummarySchema {
  return {
    id: "019d0000-0000-7000-8000-000000000001",
    name: "Test Playlist",
    description: "A test description",
    track_count: 10,
    connector_links: [
      {
        connector_name: "spotify",
        sync_direction: "push",
        sync_status: "synced",
      },
    ],
    updated_at: "2026-01-15T12:00:00Z",
    ...overrides,
  };
}

export function makePlaylistDetail(
  overrides: Partial<PlaylistDetailSchema> = {},
): PlaylistDetailSchema {
  return {
    id: "019d0000-0000-7000-8000-000000000002",
    name: "Test Playlist",
    description: "A test description",
    track_count: 3,
    connector_links: [
      {
        connector_name: "spotify",
        sync_direction: "push",
        sync_status: "synced",
      },
    ],
    updated_at: "2026-01-15T12:00:00Z",
    entries: [],
    ...overrides,
  };
}

export function makePlaylistEntries(
  items: Array<{
    id?: string;
    title: string;
    artist: string;
    album?: string | null;
    duration_ms?: number | null;
    added_at?: string | null;
  }>,
): PlaylistEntrySchema[] {
  return items.map((item, i) => ({
    // Entry (membership) id — distinct from track.id so the same track can
    // appear twice and still be individually addressable.
    id:
      item.id ?? `019d0001-0000-7000-8000-${String(i + 100).padStart(12, "0")}`,
    position: i + 1,
    track: {
      id: `019d0000-0000-7000-8000-${String(i + 100).padStart(12, "0")}`,
      title: item.title,
      artists: [{ name: item.artist }],
      album: item.album ?? null,
      duration_ms: item.duration_ms ?? null,
    },
    added_at: item.added_at ?? null,
  }));
}

export function makeLibraryTrack(
  overrides: Partial<LibraryTrackSchema> = {},
): LibraryTrackSchema {
  return {
    id: "019d0000-0000-7000-8000-000000000001",
    title: "Test Track",
    artists: [{ name: "Test Artist" }],
    album: null,
    duration_ms: 210_000,
    isrc: null,
    connector_names: ["spotify"],
    is_liked: false,
    outside_library: false,
    preference: null,
    tags: [],
    ...overrides,
  };
}

export function makeOperationRunSummary(
  overrides: Partial<OperationRunSummarySchema> = {},
): OperationRunSummarySchema {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    operation_id: null,
    operation_type: "import_lastfm_history",
    started_at: "2026-04-26T10:00:00Z",
    ended_at: "2026-04-26T10:01:00Z",
    status: "complete",
    counts: { tracks: 100 },
    issue_count: 0,
    retryable: false,
    initiated_by: "manual",
    touched: [],
    ...overrides,
  };
}

export function makeArtistSummary(
  overrides: Partial<ArtistSummarySchema> = {},
): ArtistSummarySchema {
  return {
    id: "019dbf00-0000-7000-8000-000000000001",
    name: "Test Artist",
    mbid: null,
    kind: null,
    track_count: 0,
    play_count: 0,
    is_favorited: false,
    connectors: ["spotify"],
    ...overrides,
  };
}

export function makeAlbumSummary(
  overrides: Partial<AlbumSummarySchema> = {},
): AlbumSummarySchema {
  return {
    id: "019dc000-0000-7000-8000-000000000001",
    title: "Test Album",
    artists: [{ name: "Test Artist" }],
    is_various: false,
    album_type: null,
    secondary_types: [],
    release_date: null,
    release_group_mbid: null,
    cover_url: null,
    track_count: 0,
    play_count: 0,
    connectors: ["spotify"],
    ...overrides,
  };
}

/** An album that holds `tracks`, and counts them. */
export function makeAlbumDetail(
  tracks: AlbumTrackSchema[] = [],
  overrides: Partial<AlbumDetailSchema> = {},
): AlbumDetailSchema {
  return {
    ...makeAlbumSummary({ track_count: tracks.length }),
    tracks,
    connector_mappings: [],
    details_pending: false,
    ...overrides,
  };
}
