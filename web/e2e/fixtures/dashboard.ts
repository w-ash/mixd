/** Dashboard statistics and match-method health. */
import type {
  DashboardStatsSchema,
  MatchMethodHealthSchema,
  MethodHealthStatSchema,
} from "../../src/api/generated/model";
import { type ApiMocks, json } from "./route-mock";

const STATS: DashboardStatsSchema = {
  total_tracks: 18_412,
  total_plays: 96_250,
  total_playlists: 15,
  total_liked: 4_307,
  total_favorite_artists: 86,
  tracks_by_connector: {
    spotify: 15_120,
    lastfm: 11_894,
    apple_music: 2_306,
    musicbrainz: 9_771,
  },
  plays_by_connector: { spotify: 41_038, lastfm: 55_212 },
  liked_by_connector: { spotify: 4_190, lastfm: 1_522 },
  playlists_by_connector: { spotify: 9, apple_music: 2 },
  preference_counts: { star: 212, yah: 840, hmm: 317, nah: 95 },
};

/** A new account, which gets the first-steps cards in place of the statistics. */
const NO_STATS: DashboardStatsSchema = {
  total_tracks: 0,
  total_plays: 0,
  total_playlists: 0,
  total_liked: 0,
  total_favorite_artists: 0,
  tracks_by_connector: {},
  plays_by_connector: {},
  liked_by_connector: {},
  playlists_by_connector: {},
  preference_counts: {},
};

type Method = Pick<
  MethodHealthStatSchema,
  | "match_method"
  | "connector_name"
  | "category"
  | "description"
  | "total_count"
  | "recent_count"
  | "avg_confidence"
>;

const method = (stat: Method): MethodHealthStatSchema => ({
  min_confidence: 40,
  max_confidence: 100,
  band_reject: 0,
  band_review: 0,
  band_accept: 0,
  band_certain: stat.total_count,
  ...stat,
});

const METHODS: MethodHealthStatSchema[] = [
  method({
    match_method: "direct_import",
    connector_name: "spotify",
    category: "Primary Import",
    description: "Standard Spotify import",
    total_count: 14_890,
    recent_count: 212,
    avg_confidence: 99.8,
  }),
  method({
    match_method: "lastfm_import",
    connector_name: "lastfm",
    category: "Primary Import",
    description: "Standard Last.fm import (with confidence)",
    total_count: 9_404,
    recent_count: 188,
    avg_confidence: 84.2,
  }),
  method({
    match_method: "isrc_match",
    connector_name: "spotify",
    category: "Identity Resolution",
    description: "ISRC dedup across services",
    total_count: 3_211,
    recent_count: 41,
    avg_confidence: 95.6,
  }),
  method({
    match_method: "mbid_match",
    connector_name: "musicbrainz",
    category: "Identity Resolution",
    description: "MusicBrainz ID bridging",
    total_count: 1_870,
    recent_count: 9,
    avg_confidence: 92.4,
  }),
  method({
    match_method: "lastfm_discovery",
    connector_name: "spotify",
    category: "Cross-Service Discovery",
    description: "Spotify found via Last.fm enrichment",
    total_count: 1_034,
    recent_count: 27,
    avg_confidence: 71.3,
  }),
  method({
    match_method: "search_fallback",
    connector_name: "spotify",
    category: "Error Recovery",
    description: "Dead Spotify ID → search fallback",
    total_count: 143,
    recent_count: 6,
    avg_confidence: 46.9,
  }),
];

const matchingHealth = (
  stats: MethodHealthStatSchema[],
): MatchMethodHealthSchema => ({
  stats,
  total_mappings: stats.reduce((sum, stat) => sum + stat.total_count, 0),
  recent_days: 30,
  drift: {
    fallback_shares: [],
    review_inflow_7d: 0,
    review_inflow_30d: 0,
    review_pending_depth: 0,
    review_oldest_pending_days: null,
    review_pending_by_method: {},
    isrc_suspect_pending_count: 0,
    confidence_evidence_divergence_count: 0,
    rejected_pairs_active: 0,
    no_match_pending: 0,
    dead_id_candidates: 0,
  },
});

export const dashboardMocks: ApiMocks = {
  "GET /stats/dashboard": json(STATS),
  "GET /stats/matching": json(matchingHealth(METHODS)),
};

export const emptyDashboard: ApiMocks = {
  "GET /stats/dashboard": json(NO_STATS),
  "GET /stats/matching": json(matchingHealth([])),
  "GET /schedules": json({ data: [] }),
};
