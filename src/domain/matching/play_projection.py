"""Deterministic projection of the play observation ledger.

Canonical plays are a pure function of the ``connector_plays`` observation
*set*: every source record is an immutable observation of a listening event,
and this module decides which observations describe the same event and which
field values survive. The grouping is associative, commutative, and
idempotent by construction — re-imports, arrival order, and batch boundaries
cannot change the result (the convergence guarantee v0.10.0 exists for; see
docs/backlog/play-import-convergence-findings.md).

Observation *channels* — ``(service, import_source)`` — are the unit of
grouping, not services: a Spotify GDPR export and the Spotify recently-played
API are two observers of the same listen, exactly like a Last.fm scrobble is.
``CHANNEL_SPECS`` is the multi-service seam: a future channel (Apple Music,
ListenBrainz) is one registry entry, no new merge code.

Timestamp semantics differ by channel (both Spotify channels stamp the END of
a play; Last.fm stamps the START) — comparison and the surviving ``played_at``
both use the normalized start time (findings §3: end - ms_played aligns
sources to ±5s for 80% of true pairs; unnormalized, 92% would miss). How far
back an end stamp sits from its start is *ledger data*, never a per-channel
branch: an observation carries its own listened ``ms_played`` or, when its
channel cannot observe one, a shift its importer derived
(:data:`START_SHIFT_MS_KEY`).

The grouping invariant reads "one *listen* per channel per event", not one
*record*: a channel can write one listen down several times. Two independent
rules turn its records into that single observation before any cross-channel
pairing happens — the jittered-duplicate collapse (:func:`_one_observation`,
v0.10.3 C2) and the listening-island consolidation (:func:`_island_runs`,
v0.10.3 C9). They are disjoint by construction: duplicates repeat one
``ms_played``, island segments partition a listen into different ones.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import UUID

from attrs import define, evolve, field

from src.domain.entities import ConnectorTrackPlay
from src.domain.entities.operations import TrackContextFields
from src.domain.entities.shared import JsonValue
from src.domain.matching.text_normalization import normalize_for_comparison

# Cross-channel grouping tolerances (domain business rules; findings §3/§4).
# 30s catches 82.7% of true pairs after start-time normalization; the wider
# window is the fallback when normalization quality is uncertain (an end-time
# observation without ms_played) or a channel's semantics are uncalibrated.
CROSS_CHANNEL_TOLERANCE_SECONDS: Final = 30.0
CROSS_CHANNEL_TOLERANCE_FALLBACK_SECONDS: Final = 180.0

# An end-time observation's normalized start shifts back by at most this much.
# The projection service's chunk fetch margin equals this constant — the clamp
# is what turns "every group's members are visible to its owning chunk" from
# an assumption into an invariant (multi-hour ms_played values are real:
# sleep/ambient tracks in GDPR exports run 8h+; unclamped, such a row's group
# would be owned by no chunk and silently never projected).
MAX_NORMALIZED_START_SHIFT: Final = timedelta(hours=6)

# Ledger key naming how far back an observation's ``played_at`` sits from the
# start of the play, in milliseconds. It is the seam for an end-stamping
# channel that cannot observe listened time: the importer derives the shift
# from its payload and writes it as data, so the projection needs no branch for
# that channel (v0.10.3 C1 — the Spotify recently-played API stamps the END and
# reports no ``ms_played``, leaving every observation a track-length adrift).
# Never a stand-in for ``ms_played`` itself: survivorship takes the first
# non-null ``ms_played``, so a derived duration written there would corrupt
# listening-time statistics the moment it won a merge.
START_SHIFT_MS_KEY: Final = "start_shift_ms"

# Ledger key naming how far the true start of a play can be from ``played_at``, in
# milliseconds, on a channel that observes no clock (:attr:`ChannelSpec.timed`). Such
# an importer knows only that the play came between two polls. It stamps the middle and
# writes half the gap here, so the error of a play is data and no fixed number.
TIME_ERROR_MS_KEY: Final = "time_error_ms"

# The largest such error that pairing trusts: a gap of three and a half hours, where
# polls come two hours apart at most. Every chunk of the projection fetches this much
# more on each side (:data:`MAX_EVENT_SPREAD`), so that a guess and the play it joins
# are never in two chunks. Two plays that compete for one guess can be twice this
# apart, which the normalization clamp in the same margin covers.
MAX_TIME_ERROR: Final = timedelta(minutes=105)

# Same-channel duplicate window (v0.10.3 C2). Spotify's export emits a play
# twice with timestamps 1-3s apart and byte-identical ``ms_played`` — 435 such
# pairs in the reference corpus, invisible to both the ledger's ON CONFLICT key
# and the exact-instant collapse because ``played_at`` differs. Sized from the
# observed jitter band; the *safety* argument is the ``ms_played`` bound in
# :func:`_one_observation` rather than this constant.
SAME_CHANNEL_JITTER_SECONDS: Final = 3.0

# Listening-island continuation window (v0.10.3 C9). A player that is
# interrupted mid-track — a device handover, an app relaunch, the listener
# clicking back into the row — writes the rest of the listen as a further
# record whose start abuts the previous record's end. Sized from the reference
# corpus: 4,416 such adjacencies at 30s across 206,900 islands, with no cliff
# in the gap distribution, so this is the same "resumed without an intervening
# decision" band findings §3 uses cross-channel rather than a measured edge.
# Widening it recovers a little more (82 rescued listens at 60s against 64
# here) and risks chaining separate listens; the safety argument is the
# completion signal below, not this number.
ISLAND_CONTINUATION_GAP_SECONDS: Final = 30.0

# How far an island may run from its own start. Islands are chains, so per-link
# gap bounds alone leave the total span unbounded, and the span is what the
# projection service's chunk fetch margin has to cover for the chunk that owns
# an island to see all of its segments. The reference corpus tops out at 2,121s
# across at most 13 segments, so an hour is far above anything observed and far
# below the normalization clamp the fetch margin already pays for.
MAX_ISLAND_SPAN: Final = timedelta(hours=1)

_MS_PER_SECOND: Final = 1000

# Spotify URI shape ("spotify:track:<22-char id>") — inlined here because the
# domain kernel cannot import config constants.
_SPOTIFY_URI_PARTS: Final = 3
_SPOTIFY_TRACK_ID_LENGTH: Final = 22


# --------------------------------------------------------------------------- #
# Play context builders — pure functions of one observation.                  #
#                                                                             #
# Ported byte-identically (key set) from the connector play resolvers so the  #
# projection can rebuild canonical context from the ledger alone — the        #
# rebuild command has no resolver in the loop. The key set is persisted into  #
# track_plays.context; changing it is user-visible data drift.                #
# --------------------------------------------------------------------------- #

_LASTFM_KNOWN_KEYS: Final = (
    "lastfm_track_url",
    "lastfm_artist_url",
    "lastfm_album_url",
    "mbid",
    "artist_mbid",
    "album_mbid",
    "streamable",
    "loved",
)

_SPOTIFY_KNOWN_KEYS: Final = (
    TrackContextFields.PLATFORM,
    TrackContextFields.COUNTRY,
    TrackContextFields.REASON_START,
    TrackContextFields.REASON_END,
    TrackContextFields.SHUFFLE,
    "skipped",
    TrackContextFields.OFFLINE,
    TrackContextFields.INCOGNITO_MODE,
    "track_uri",
)

# The recently-played API's own metadata shape — a different set from the
# export's, which is why the two Spotify channels need separate builders.
_SPOTIFY_API_KNOWN_KEYS: Final = (
    "track_uri",
    "duration_ms",
    "context_type",
    "context_uri",
    START_SHIFT_MS_KEY,
)

# Matches the resolvers' persisted marker; kept for context-shape continuity.
_ARCHITECTURE_VERSION: Final = "connector_plays_deferred_resolution"
# The spotify resolver's per-run resolution method (direct/redirect/fallback)
# is not reconstructible from the ledger; the projection records the stable
# resolver marker instead ("spotify_connector_play_resolver").
_SPOTIFY_RESOLUTION_METHOD: Final = "spotify_connector_play_resolver"
_LASTFM_RESOLUTION_METHOD: Final = "lastfm_connector_play_resolver"


def spotify_id_from_uri(spotify_uri: str) -> str | None:
    """Extract the track id from a ``spotify:track:<id>`` URI, else None.

    The single implementation — the Spotify resolver delegates here so
    import-time and rebuild-time context derive identical ids.
    """
    parts = spotify_uri.split(":")
    if len(parts) != _SPOTIFY_URI_PARTS or parts[0] != "spotify" or parts[1] != "track":
        return None
    track_id = parts[2]
    if (
        len(track_id) == _SPOTIFY_TRACK_ID_LENGTH
        and track_id.replace("_", "a").replace("-", "a").isalnum()
    ):
        return track_id
    return None


def _passthrough(
    metadata: Mapping[str, JsonValue], known: Iterable[str]
) -> dict[str, JsonValue]:
    known_set = set(known)
    return {k: v for k, v in metadata.items() if k not in known_set}


def _lastfm_context(entry: ConnectorTrackPlay) -> dict[str, JsonValue]:
    md = entry.service_metadata
    return {
        "track_name": entry.track_name,
        "artist_name": entry.artist_name,
        "album_name": entry.album_name,
        "lastfm_track_url": md.get("lastfm_track_url"),
        "lastfm_artist_url": md.get("lastfm_artist_url"),
        "lastfm_album_url": md.get("lastfm_album_url"),
        "mbid": md.get("mbid"),
        "artist_mbid": md.get("artist_mbid"),
        "album_mbid": md.get("album_mbid"),
        "streamable": md.get("streamable"),
        "loved": md.get("loved"),
        "resolution_method": _LASTFM_RESOLUTION_METHOD,
        "architecture_version": _ARCHITECTURE_VERSION,
        **_passthrough(md, _LASTFM_KNOWN_KEYS),
    }


def _spotify_context(entry: ConnectorTrackPlay) -> dict[str, JsonValue]:
    md = entry.service_metadata
    track_uri = md.get("track_uri")
    spotify_id = None
    if isinstance(track_uri, str):
        spotify_id = spotify_id_from_uri(track_uri)
    if spotify_id is None and entry.connector_track_identifier.startswith(
        "spotify:track:"
    ):
        spotify_id = spotify_id_from_uri(entry.connector_track_identifier)
    return {
        TrackContextFields.TRACK_NAME: entry.track_name,
        TrackContextFields.ARTIST_NAME: entry.artist_name,
        TrackContextFields.ALBUM_NAME: entry.album_name,
        TrackContextFields.PLATFORM: md.get("platform"),
        TrackContextFields.COUNTRY: md.get("country"),
        TrackContextFields.REASON_START: md.get("reason_start"),
        TrackContextFields.REASON_END: md.get("reason_end"),
        TrackContextFields.SHUFFLE: md.get("shuffle"),
        "skipped": md.get("skipped"),
        TrackContextFields.OFFLINE: md.get("offline"),
        TrackContextFields.INCOGNITO_MODE: md.get("incognito_mode", False),
        "spotify_track_uri": md.get("track_uri"),
        "spotify_track_id": spotify_id,
        "resolution_method": _SPOTIFY_RESOLUTION_METHOD,
        "architecture_version": _ARCHITECTURE_VERSION,
        **_passthrough(md, _SPOTIFY_KNOWN_KEYS),
    }


def _spotify_api_context(entry: ConnectorTrackPlay) -> dict[str, JsonValue]:
    """Context for a recently-played API observation.

    Deliberately NOT ``_spotify_context``: the API reports none of the export's
    behavioral fields (platform, country, reason_start/end, shuffle, skipped,
    offline, incognito), so reusing that builder would persist a context of
    nulls that reads as "we observed these and they were empty". What the API
    does uniquely observe is playback *context* — the playlist or album the
    play came from.
    """
    md = entry.service_metadata
    track_uri = md.get("track_uri")
    spotify_id = spotify_id_from_uri(track_uri) if isinstance(track_uri, str) else None
    return {
        TrackContextFields.TRACK_NAME: entry.track_name,
        TrackContextFields.ARTIST_NAME: entry.artist_name,
        TrackContextFields.ALBUM_NAME: entry.album_name,
        "spotify_track_uri": track_uri,
        "spotify_track_id": spotify_id,
        "context_type": md.get("context_type"),
        "context_uri": md.get("context_uri"),
        # The track's length, which is what the API observes in place of a
        # listened duration; never a stand-in for ms_played, which stays null
        # on this channel. Its derived END→START shift is ledger data
        # (START_SHIFT_MS_KEY), read by normalization rather than rendered here.
        "duration_ms": md.get("duration_ms"),
        "resolution_method": _SPOTIFY_RESOLUTION_METHOD,
        "architecture_version": _ARCHITECTURE_VERSION,
        **_passthrough(md, _SPOTIFY_API_KNOWN_KEYS),
    }


def _generic_context(entry: ConnectorTrackPlay) -> dict[str, JsonValue]:
    return {
        "track_name": entry.track_name,
        "artist_name": entry.artist_name,
        "album_name": entry.album_name,
        "resolution_method": "play_projection",
        "architecture_version": _ARCHITECTURE_VERSION,
        **_passthrough(entry.service_metadata, (TIME_ERROR_MS_KEY,)),
    }


@define(frozen=True, slots=True)
class CompletionSignal:
    """How a channel says an observation reached the end of the track.

    The one thing that separates an interrupted listen from a repeat: three
    back-to-back records of one track abut identically whether the listener
    was interrupted twice or played it three times through. Measured over the
    reference corpus, adjacent same-track records whose predecessor ended
    ``trackdone`` sum to 1.79x the track's duration (85% overshoot it), while
    every other class sums to 1.14x or less — so a declared completion is a
    listen boundary and nothing else in the export's vocabulary is.

    Declared per channel rather than read inline because ``reason_end`` is the
    Spotify *export's* word for this; a channel that reports completion some
    other way registers its own key here and inherits the rule.

    Attributes:
        metadata_key: Service-metadata key carrying the channel's end reason.
        completed_value: The value that means "played to the end".
    """

    metadata_key: str
    completed_value: str


@define(frozen=True, slots=True)
class ChannelSpec:
    """Per-channel grouping behavior — the one place a channel is described.

    Attributes:
        name: Canonical channel name; used in ``merged_from_<name>`` context
            keys and stats.
        service: Service the channel observes (``TrackPlay.service`` value).
        import_source: Ledger ``import_source`` value the channel writes.
        priority: Survivorship rank — lower wins (richest data first).
        time_semantics: What ``played_at`` marks on this channel's records.
        timestamp_quality: Higher wins the surviving ``played_at`` — a channel
            that knows the true start (Last.fm) outranks one whose start is
            derived (export end - ms_played, pause-skewed; findings §3), and a
            channel that only approximates (Apple poll-window) ranks below
            every channel that knows.
        context_builder: Builds the persisted play context for one of this
            channel's observations. Lives here rather than in a service-keyed
            if-chain because two channels of the same service can observe
            different things — the Spotify export carries behavioral fields
            (shuffle, skip reasons) the recently-played API never sees, so a
            per-service builder would hand API plays an export-shaped context
            full of nulls.
        timed: The channel observes a clock. One that doesn't writes the error of
            its guess into the ledger (:data:`TIME_ERROR_MS_KEY`), and pairs with
            at most one play that the others agree on.
        completion_signal: How this channel declares a record ran to the end of
            the track. Islands are only consolidated on a channel that has one:
            without it, "interrupted then resumed" and "played twice" are
            indistinguishable, and guessing costs the user a real listen.
    """

    name: str
    service: str
    import_source: str
    priority: int
    time_semantics: Literal["start", "end"]
    timestamp_quality: int
    context_builder: Callable[[ConnectorTrackPlay], dict[str, JsonValue]]
    timed: bool = True
    completion_signal: CompletionSignal | None = None


# Channel registry — priority order per findings §6:
# spotify_export > spotify_api > mixd > lastfm.
CHANNEL_SPECS: Final[Mapping[tuple[str, str], ChannelSpec]] = {
    ("spotify", "spotify_export"): ChannelSpec(
        name="spotify_export",
        service="spotify",
        import_source="spotify_export",
        priority=0,
        time_semantics="end",
        timestamp_quality=2,
        context_builder=_spotify_context,
        completion_signal=CompletionSignal(
            metadata_key=TrackContextFields.REASON_END, completed_value="trackdone"
        ),
    ),
    ("spotify", "spotify_api"): ChannelSpec(
        name="spotify_api",
        service="spotify",
        import_source="spotify_api",
        priority=1,
        # Calibrated 2026-08 (v0.10.3 C1): median lastfm-minus-api offset
        # -205.8s against a 219.7s median track length, 90/90 nearest pairs
        # one-directional. The channel reports no ms_played, so its shift back
        # to the start rides on START_SHIFT_MS_KEY; an observation without one
        # (a partial play, or a row written before calibration) normalizes to
        # its raw stamp and pairs at the wide fallback tolerance.
        time_semantics="end",
        # Below the export's: that channel's start is derived from an *observed*
        # listened duration, this one's from the track's nominal length.
        timestamp_quality=1,
        context_builder=_spotify_api_context,
    ),
    ("mixd", "manual"): ChannelSpec(
        name="mixd",
        service="mixd",
        import_source="manual",
        priority=2,
        time_semantics="start",
        timestamp_quality=2,
        context_builder=_generic_context,
    ),
    ("lastfm", "lastfm_api"): ChannelSpec(
        name="lastfm",
        service="lastfm",
        import_source="lastfm_api",
        priority=3,
        time_semantics="start",
        # Native second-precision true start — beats the export's derived
        # (pause-skewed) start for the surviving timestamp (findings §3).
        timestamp_quality=3,
        context_builder=_lastfm_context,
    ),
    ("apple", "apple_api"): ChannelSpec(
        name="apple_api",
        service="apple",
        import_source="apple_api",
        priority=4,
        # The importer stamps a poll-window midpoint and calls it the start —
        # nothing END-shaped exists to normalize away.
        time_semantics="start",
        # Below every existing channel: the feed observes no clock at all, so
        # this channel's presence may create a play the others missed, but its
        # guessed timestamp must never win a merge against an observed one.
        timestamp_quality=0,
        context_builder=_generic_context,
        timed=False,
        # No completion vocabulary: islands never consolidate here, so an
        # interrupted-and-resumed listen is not guessed into one play.
        completion_signal=None,
    ),
}


# How far apart the starts of one event's observations can be. An event holds at most
# one observation per channel. Those with a clock form a chain of pairs, and each one
# without a clock hangs on that chain by one pair of its own.
MAX_EVENT_SPREAD: Final = timedelta(
    seconds=CROSS_CHANNEL_TOLERANCE_FALLBACK_SECONDS * (len(CHANNEL_SPECS) - 1)
) + MAX_TIME_ERROR * sum(not spec.timed for spec in CHANNEL_SPECS.values())


class UnknownChannelError(ValueError):
    """An observation's (service, import_source) has no registered ChannelSpec.

    Fails loud by design: a new channel must register its spec (that registry
    entry IS the multi-service seam) — silently defaulting would mis-rank its
    observations in every merge.
    """


def _registered_channel(entry: ConnectorTrackPlay) -> ChannelSpec | None:
    """The observation's channel spec, or None when its channel is unregistered."""
    return CHANNEL_SPECS.get((entry.service, entry.import_source or ""))


def channel_for(entry: ConnectorTrackPlay) -> ChannelSpec:
    """Resolve an observation's channel spec, raising on unregistered channels."""
    spec = _registered_channel(entry)
    if spec is None:
        raise UnknownChannelError(
            f"No ChannelSpec registered for "
            f"{(entry.service, entry.import_source or '')!r} — add it to "
            f"play_projection.CHANNEL_SPECS"
        )
    return spec


def start_shift(entry: ConnectorTrackPlay, spec: ChannelSpec) -> timedelta | None:
    """How far back this observation's ``played_at`` sits from the play's start.

    Zero on a start-stamping channel. On an end-stamping one it is the
    observation's own listened ``ms_played`` — or, when its channel cannot
    observe one, the shift its importer derived and wrote to the ledger
    (:data:`START_SHIFT_MS_KEY`). Observed beats derived: a listened duration
    is what actually elapsed, a derived shift only what could have.

    ``None`` means "this end stamp cannot be normalized" — the caller keeps the
    raw timestamp and widens pairing to the fallback tolerance. Clamped to
    ``MAX_NORMALIZED_START_SHIFT`` so the shift can never exceed the chunk fetch
    margin.
    """
    if spec.time_semantics == "start":
        return timedelta(0)
    shift_ms = entry.ms_played or _stored_ms(entry, START_SHIFT_MS_KEY)
    if not shift_ms:
        return None
    return min(timedelta(milliseconds=shift_ms), MAX_NORMALIZED_START_SHIFT)


def time_error(entry: ConnectorTrackPlay, spec: ChannelSpec) -> timedelta:
    """How far the play can have started from where this observation puts it.

    Zero on a channel that observes a clock.
    """
    error_ms = None if spec.timed else _stored_ms(entry, TIME_ERROR_MS_KEY)
    return min(timedelta(milliseconds=error_ms or 0), MAX_TIME_ERROR)


def _stored_ms(entry: ConnectorTrackPlay, key: str) -> int | None:
    """A duration that the importer derived for this observation, if it has one."""
    value = entry.service_metadata.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def normalized_start_time(entry: ConnectorTrackPlay, spec: ChannelSpec) -> datetime:
    """An observation's played_at normalized to the START of the play."""
    return entry.played_at - (start_shift(entry, spec) or timedelta(0))


def observation_end(entry: ConnectorTrackPlay, spec: ChannelSpec) -> datetime:
    """When this observation stopped playing, whatever its channel stamps.

    Start plus listened time, so it reads the same on a start-stamping and an
    end-stamping channel — the island rule compares one record's end against
    the next one's start and must not care which end the channel wrote down.
    """
    return normalized_start_time(entry, spec) + timedelta(
        milliseconds=entry.ms_played or 0
    )


def completion_verdict(entry: ConnectorTrackPlay, spec: ChannelSpec) -> bool | None:
    """Did this observation reach the end of its track, per its own channel?

    ``None`` means the channel did not say — either it declares no
    :class:`CompletionSignal` at all, or this record carries no value for it.
    Silence is never read as "incomplete": that reading would let a repeat
    chain on an unannotated channel merge into one listen, and losing a real
    play is a worse error than leaving a fragmented one fragmented.
    """
    signal = spec.completion_signal
    if signal is None:
        return None
    observed = entry.service_metadata.get(signal.metadata_key)
    if not isinstance(observed, str) or not observed:
        return None
    return observed == signal.completed_value


def _pair_tolerance(
    a: ConnectorTrackPlay,
    a_spec: ChannelSpec,
    b: ConnectorTrackPlay,
    b_spec: ChannelSpec,
) -> float:
    """Pairing tolerance for two observations (seconds)."""
    error = (time_error(a, a_spec) + time_error(b, b_spec)).total_seconds()
    # An end stamp that could not be normalized still sits a play-length from
    # its start, so the pair only gets the tight window when both sides were
    # normalizable.
    for entry, spec in ((a, a_spec), (b, b_spec)):
        if start_shift(entry, spec) is None:
            return error + CROSS_CHANNEL_TOLERANCE_FALLBACK_SECONDS
    return error + CROSS_CHANNEL_TOLERANCE_SECONDS


def bridge_key(entry: ConnectorTrackPlay) -> str:
    """Exact-normalized identity key used to bridge divergent resolutions.

    All observed cross-source resolution divergence is casing/punctuation
    (findings §5b) — an exact normalized artist::title bridge captures it
    entirely; no fuzzy escalation (§8.3).
    """
    return (
        f"{normalize_for_comparison(entry.artist_name)}"
        f"::{normalize_for_comparison(entry.track_name)}"
    )


@define(frozen=True, slots=True)
class PlayGroup:
    """One listening event: its observing members plus absorbed duplicates.

    ``members`` are the per-channel representatives (at most one per channel —
    the grouping invariant) sorted by (priority, id); survivorship reads them.
    The other two hold the same-channel records :func:`_collapse_same_channel`
    folded into a member, kept apart because they say opposite things about the
    data: ``absorbed`` are duplicate writes of one listen and contribute no
    field value, while ``segments`` are real parts of it whose listened time is
    already summed into their representative's ``ms_played``. All three
    contribute ledger membership.
    """

    members: tuple[ConnectorTrackPlay, ...]
    absorbed: tuple[ConnectorTrackPlay, ...] = ()
    segments: tuple[ConnectorTrackPlay, ...] = ()

    @property
    def member_ids(self) -> tuple[UUID, ...]:
        """Every ledger observation this event covers."""
        return tuple(e.id for e in (*self.members, *self.absorbed, *self.segments))

    @property
    def divergent(self) -> bool:
        """True when members resolved to more than one canonical track —
        the identity-layer defect the bridge papers over at the play layer."""
        return len({e.resolved_track_id for e in self.members}) > 1


@define(frozen=True, slots=True)
class ProjectedPlay:
    """Survivorship output for one group — the canonical play's field values."""

    track_id: UUID
    service: str
    played_at: datetime
    user_id: str
    ms_played: int | None
    context: Mapping[str, JsonValue] | None
    source_services: tuple[str, ...]
    import_timestamp: datetime | None
    import_source: str | None
    import_batch_id: str | None
    member_ids: tuple[UUID, ...]
    divergent: bool


@define(frozen=True, slots=True)
class ProjectionResult:
    """Groups + merged plays + convergence stats for a set of observations."""

    groups: list[PlayGroup]
    plays: list[ProjectedPlay]
    stats: dict[str, int] = field(factory=dict)


class _UnionFind:
    """Disjoint sets over entry indices, tracking each root's channel names.

    The channel-set gate enforces the grouping invariant: a listening event is
    observed at most once per channel, so two components may union only when
    their channel sets are disjoint. This is what keeps two skip-restarts on
    the same channel distinct even through cross-channel chains.
    """

    def __init__(self, channel_names: Sequence[str]) -> None:
        self._parent = list(range(len(channel_names)))
        self._channels: list[set[str]] = [{name} for name in channel_names]

    def find(self, i: int) -> int:
        root = i
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[i] != root:  # path compression
            self._parent[i], i = root, self._parent[i]
        return root

    def try_union(self, a: int, b: int) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb or self._channels[ra] & self._channels[rb]:
            return False
        self._parent[rb] = ra
        self._channels[ra] |= self._channels[rb]
        self._channels[rb] = set()
        return True


def _one_observation(a: ConnectorTrackPlay, b: ConnectorTrackPlay) -> bool:
    """Are these two records of one track on one channel the same observation?

    Two rules, unioned:

    * **Same instant** — identical ``played_at``, whatever ``ms_played`` says
      (findings §7: 266 such pairs inside the GDPR export defeat the ledger's
      ON CONFLICT key, which includes ``ms_played``).
    * **Jittered** — byte-identical ``ms_played`` a few seconds apart (v0.10.3
      C2). Spotify's export writes these upstream; the ledger sees two rows and
      counts the listen twice.

    The second rule cannot swallow a genuine repeat: two real plays of one
    track run back to back, so their end stamps sit at least the second play's
    listened duration apart — and with the two durations identical, that is
    ``ms_played`` itself. Bounding the window by ``ms_played`` therefore makes
    a genuine pair unreachable by arithmetic rather than by luck, and keeps the
    rule off channels that report no listened time at all.

    It also cannot swallow the segments of an interrupted listen: those differ
    in ``ms_played``, which is exactly what distinguishes them (v0.10.3 C9).
    """
    delta = abs((a.played_at - b.played_at).total_seconds())
    if delta == 0:
        return True
    if a.ms_played != b.ms_played or not a.ms_played:
        return False
    return delta <= min(SAME_CHANNEL_JITTER_SECONDS, a.ms_played / _MS_PER_SECOND)


def _duplicate_clusters(
    bucket: Sequence[ConnectorTrackPlay],
) -> list[list[ConnectorTrackPlay]]:
    """Partition one (user, channel, track) bucket into single observations.

    ``bucket`` is ordered by (played_at, id), so the forward scan can stop at
    the jitter window. The partition is the transitive closure of
    :func:`_one_observation` — an equivalence relation, hence independent of
    input order, which is what keeps the collapse convergent.
    """
    parent = list(range(len(bucket)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, left in enumerate(bucket):
        for j in range(i + 1, len(bucket)):
            right = bucket[j]
            if (
                right.played_at - left.played_at
            ).total_seconds() > SAME_CHANNEL_JITTER_SECONDS:
                break
            if _one_observation(left, right):
                roots = (find(i), find(j))
                parent[max(roots)] = min(roots)

    clusters: dict[int, list[ConnectorTrackPlay]] = defaultdict(list)
    for i, entry in enumerate(bucket):
        clusters[find(i)].append(entry)
    return list(clusters.values())


def _continues_island(
    island: Sequence[ConnectorTrackPlay],
    candidate: ConnectorTrackPlay,
    spec: ChannelSpec,
) -> bool:
    """Is ``candidate`` the rest of the listen ``island`` has so far?

    Four conditions, all necessary:

    * The island's last record is **declared incomplete** by its channel. A
      completed record ends the listen, which is what keeps a repeat chain
      three plays instead of one; an undeclared one ends it too (see
      :func:`completion_verdict`).
    * Both sides report listened time — without it there is no end to abut
      against and no duration to sum.
    * The candidate's start abuts that record's end within
      :data:`ISLAND_CONTINUATION_GAP_SECONDS`, in either direction (the
      corpus's gaps run mildly negative as often as positive).
    * The island stays inside :data:`MAX_ISLAND_SPAN` of its own start.
    """
    previous = island[-1]
    if completion_verdict(previous, spec) is not False:
        return False
    if previous.ms_played is None or candidate.ms_played is None:
        return False
    gap = (
        normalized_start_time(candidate, spec) - observation_end(previous, spec)
    ).total_seconds()
    if abs(gap) > ISLAND_CONTINUATION_GAP_SECONDS:
        return False
    span = observation_end(candidate, spec) - normalized_start_time(island[0], spec)
    return span <= MAX_ISLAND_SPAN


def _island_runs(
    units: Sequence[ConnectorTrackPlay], spec: ChannelSpec | None
) -> list[list[ConnectorTrackPlay]]:
    """Partition one channel's records of one track into listening islands.

    ``units`` must be sorted by (played_at, id). A channel with no declared
    completion signal — or an unregistered one — yields singletons: consecutive
    records there could equally be a repeat, and the projection does not guess.
    """
    if spec is None or spec.completion_signal is None:
        return [[unit] for unit in units]
    runs: list[list[ConnectorTrackPlay]] = []
    for unit in units:
        if runs and _continues_island(runs[-1], unit, spec):
            runs[-1].append(unit)
        else:
            runs.append([unit])
    return runs


def _island_representative(
    island: Sequence[ConnectorTrackPlay], spec: ChannelSpec
) -> ConnectorTrackPlay:
    """One record standing for a whole listen, carrying its total listened time.

    The earliest segment represents, because the island's start is the field
    the rest of the projection reads (pairing, chunk ownership, the surviving
    ``played_at``) and that segment is the one that owns it — and its context
    describes how the listen *began*, which is the half a reader wants. Its
    ``ms_played`` is restated as the island's total and its stamp moved to the
    end that total implies, so both derived values are the listen's rather
    than the fragment's. Keeping the segment's own id is what lets membership
    edges, absorbed siblings, and survivorship tiebreaks stay untouched.
    """
    if len(island) == 1:
        return island[0]
    listened = sum(segment.ms_played or 0 for segment in island)
    start = normalized_start_time(island[0], spec)
    stamped_at = (
        start + timedelta(milliseconds=listened)
        if spec.time_semantics == "end"
        else start
    )
    return evolve(island[0], ms_played=listened, played_at=stamped_at)


@define(frozen=True, slots=True)
class _ChannelUnits:
    """One channel's records reduced to one representative per listen.

    ``duplicates`` and ``segments`` are both keyed by representative id and are
    kept apart because they mean opposite things about the data: a duplicate is
    a record the channel should never have written, a segment is a real part of
    the listen whose time is counted.
    """

    representatives: list[ConnectorTrackPlay]
    duplicates: dict[UUID, list[ConnectorTrackPlay]]
    segments: dict[UUID, list[ConnectorTrackPlay]]

    @property
    def duplicates_collapsed(self) -> int:
        return sum(len(records) for records in self.duplicates.values())

    @property
    def island_segments_merged(self) -> int:
        return sum(len(records) for records in self.segments.values())


def _collapse_same_channel(
    entries: Sequence[ConnectorTrackPlay],
    spec_of: Callable[[ConnectorTrackPlay], ChannelSpec | None] = channel_for,
) -> _ChannelUnits:
    """Reduce a channel's records of one track to one per listening event.

    Two passes over the same (user, channel, track) bucket, in this order and
    not the other:

    1. **Duplicates** — see :func:`_one_observation`. The max-ms_played record
       represents (it saw the most of the play); ties break on the earliest
       stamp, then lowest id.
    2. **Islands** — see :func:`_island_runs`. The segments of one interrupted
       listen fold into a single representative carrying their summed listened
       time (:func:`_island_representative`).

    Duplicates first because a surviving twin would otherwise be counted twice
    into an island's total. The reverse never happens: a duplicate pair's
    second record starts a whole ``ms_played`` *before* the first one ends, so
    it can only read as a continuation for plays shorter than the island gap —
    and by then the duplicate pass has already removed it.

    ``spec_of`` is how :func:`group_into_islands` reuses both passes on raw
    ledger rows: it resolves unregistered channels to None (singleton islands)
    where the projection's own call insists every channel is registered.
    """
    buckets: dict[tuple[str, str, str], list[ConnectorTrackPlay]] = defaultdict(list)
    for entry in entries:
        spec = spec_of(entry)
        buckets[
            entry.user_id,
            spec.name if spec is not None else entry.service,
            entry.connector_track_identifier,
        ].append(entry)

    representatives: list[ConnectorTrackPlay] = []
    duplicates: dict[UUID, list[ConnectorTrackPlay]] = {}
    segments: dict[UUID, list[ConnectorTrackPlay]] = {}
    for bucket in buckets.values():
        bucket.sort(key=lambda e: (e.played_at, e.id))
        spec = spec_of(bucket[0])

        units: list[ConnectorTrackPlay] = []
        twins: dict[UUID, list[ConnectorTrackPlay]] = {}
        for cluster in _duplicate_clusters(bucket):
            cluster.sort(key=lambda e: (-(e.ms_played or 0), e.played_at, e.id))
            unit, *rest = cluster
            units.append(unit)
            if rest:
                twins[unit.id] = rest
        units.sort(key=lambda e: (e.played_at, e.id))

        for island in _island_runs(units, spec):
            # spec is None ⇒ every run is a singleton, which represents itself.
            representative = (
                island[0] if spec is None else _island_representative(island, spec)
            )
            representatives.append(representative)
            # A twin of any segment stays a duplicate — it belongs to the
            # record it repeats, not to the listen the segments compose.
            twinned = [twin for segment in island for twin in twins.get(segment.id, ())]
            if twinned:
                duplicates[representative.id] = twinned
            rest_of_island = [
                segment for segment in island if segment.id != representative.id
            ]
            if rest_of_island:
                segments[representative.id] = rest_of_island
    # Deterministic order regardless of input permutation.
    representatives.sort(key=lambda e: (e.played_at, e.id))
    return _ChannelUnits(representatives, duplicates, segments)


@define(frozen=True, slots=True)
class ListeningIsland:
    """One listen: the record standing for it, plus every row it was written as.

    ``representative`` carries the island's *summed* listened time (see
    :func:`_island_representative`); ``member_ids`` names every ledger
    observation the listen was written down as — its segments and any duplicate
    write of them — so an importer admits or drops a whole listen at once.
    """

    representative: ConnectorTrackPlay
    member_ids: tuple[UUID, ...]


def group_into_islands(
    entries: Sequence[ConnectorTrackPlay],
) -> list[ListeningIsland]:
    """Reduce observations to one record per listen — the shared definition.

    The projection consolidates islands so a fragmented listen is one canonical
    play; an importer's admission policy has to ask its question of the same
    unit, or a listen the projection would treat as whole is judged fragment by
    fragment. Both run :func:`_collapse_same_channel`, in its order —
    duplicates before islands — so there is one answer: a jittered twin repeats
    a listen rather than extending it, and summing its ``ms_played`` into an
    island's total would admit a listen the projection never sees.

    Unlike the projection's own call, unregistered channels are tolerated
    (their records come back as singletons) — an importer holds raw rows whose
    ``import_source`` may not yet name a registered channel.
    """
    units = _collapse_same_channel(entries, _registered_channel)
    return [
        ListeningIsland(
            representative,
            (
                representative.id,
                *(e.id for e in units.segments.get(representative.id, ())),
                *(e.id for e in units.duplicates.get(representative.id, ())),
            ),
        )
        for representative in units.representatives
    ]


def group_ledger_entries(
    entries: Sequence[ConnectorTrackPlay],
) -> tuple[list[PlayGroup], dict[str, int]]:
    """Group resolved ledger observations into listening events.

    Deterministic in the entry *set* — any permutation or batch partition of
    the same observations yields identical groups. Steps:

    1. Same-channel collapse (one channel's records of one track → one
       observation per listen — :func:`_collapse_same_channel`).
    2. Candidate pairs: cross-channel observations that resolved to the same
       canonical track — or whose exact-normalized artist::title matches (the
       resolution-divergence bridge, findings §5b) — within the pair's
       tolerance of each other on normalized start time.
    3. Greedy nearest-first one-to-one assignment: pairs sorted by
       (|Δstart|, channel priority, id); a union only happens when the two
       components share no channel (one observation per channel per event).
    4. Then each observation without a clock joins the nearest event that has room
       for it, and only that one. With two it would bridge events that lie on
       either side of it, and two listens would become one.

    Entries must all belong to one user and be resolved
    (``resolved_track_id`` set) — the caller's fetch guarantees both.
    """
    if not entries:
        return [], {
            "same_channel_collapsed": 0,
            "listening_islands_merged": 0,
            "resolution_divergence": 0,
        }

    units = _collapse_same_channel(entries)
    reps = units.representatives
    specs = [channel_for(e) for e in reps]
    starts = list(map(normalized_start_time, reps, specs, strict=True))

    largest_error = max(
        map(time_error, reps, specs, strict=True), default=timedelta(0)
    ).total_seconds()
    max_window = CROSS_CHANNEL_TOLERANCE_FALLBACK_SECONDS + 2 * largest_error

    # Enumerate candidate pairs via a sliding window over start-sorted entries.
    order = sorted(range(len(reps)), key=lambda i: (starts[i], reps[i].id))
    candidates: list[tuple[bool, float, int, int, UUID, UUID, int, int]] = []
    for pos, i in enumerate(order):
        for nxt in range(pos + 1, len(order)):
            j = order[nxt]
            delta = (starts[j] - starts[i]).total_seconds()
            if delta > max_window:
                break
            a, b = reps[i], reps[j]
            if a.user_id != b.user_id or specs[i].name == specs[j].name:
                continue
            same_track = a.resolved_track_id == b.resolved_track_id
            if not same_track and bridge_key(a) != bridge_key(b):
                continue
            if abs(delta) > _pair_tolerance(a, specs[i], b, specs[j]):
                continue
            first, second = sorted(
                (i, j), key=lambda k: (specs[k].priority, reps[k].id)
            )
            candidates.append((
                not (specs[i].timed and specs[j].timed),
                abs(delta),
                specs[first].priority,
                specs[second].priority,
                reps[first].id,
                reps[second].id,
                first,
                second,
            ))

    # Plain tuple sort: (guessed, |Δ|, priorities, ids) lead the tuple and are
    # unique per pair, so the trailing indices never influence the order.
    uf = _UnionFind([spec.name for spec in specs])
    placed: set[int] = set()
    for *_sort_key, first, second in sorted(candidates):
        untimed = {k for k in (first, second) if not specs[k].timed}
        if not untimed & placed and uf.try_union(first, second):
            placed |= untimed

    components: dict[int, list[int]] = defaultdict(list)
    for i in range(len(reps)):
        components[uf.find(i)].append(i)

    groups: list[PlayGroup] = []
    divergence = 0
    for indices in components.values():
        members = tuple(
            sorted(
                (reps[i] for i in indices),
                key=lambda e: (channel_for(e).priority, e.id),
            )
        )
        group = PlayGroup(
            members=members,
            absorbed=tuple(
                twin for m in members for twin in units.duplicates.get(m.id, ())
            ),
            segments=tuple(
                segment for m in members for segment in units.segments.get(m.id, ())
            ),
        )
        if group.divergent:
            divergence += 1
        groups.append(group)

    # Deterministic output order: by surviving start time, then winner id.
    groups.sort(
        key=lambda g: (
            normalized_start_time(g.members[0], channel_for(g.members[0])),
            g.members[0].id,
        )
    )
    return groups, {
        "same_channel_collapsed": units.duplicates_collapsed,
        "listening_islands_merged": units.island_segments_merged,
        "resolution_divergence": divergence,
    }


def merge_group(group: PlayGroup) -> ProjectedPlay:
    """Per-field survivorship over a group's members (findings §6).

    Richest data wins per *attribute*, not per record: the winner (lowest
    channel priority, then lowest id — uuid7 ids are time-ordered, so the
    tiebreak is deterministic) supplies identity and provenance fields;
    ``played_at`` comes from the best ``timestamp_quality`` member's
    normalized start; ``ms_played`` is the first non-null by priority; each
    losing member's context nests under ``merged_from_<channel>`` (today's
    persisted shape).
    """
    members = group.members
    winner = members[0]
    timestamp_member = min(
        members,
        key=lambda e: (
            -channel_for(e).timestamp_quality,
            channel_for(e).priority,
            e.id,
        ),
    )
    played_at = normalized_start_time(timestamp_member, channel_for(timestamp_member))

    ms_played = next((e.ms_played for e in members if e.ms_played is not None), None)

    source_services: list[str] = []
    for entry in members:
        if entry.service not in source_services:
            source_services.append(entry.service)

    context: dict[str, JsonValue] = dict(build_play_context(winner))
    for loser in members[1:]:
        context[f"merged_from_{channel_for(loser).name}"] = build_play_context(loser)

    if winner.resolved_track_id is None:  # caller fetches resolved rows only
        raise ValueError(f"Unresolved observation {winner.id} cannot be projected")

    return ProjectedPlay(
        track_id=winner.resolved_track_id,
        service=winner.service,
        played_at=played_at,
        user_id=winner.user_id,
        ms_played=ms_played,
        context=context or None,
        source_services=tuple(source_services),
        import_timestamp=winner.import_timestamp,
        import_source=winner.import_source,
        import_batch_id=winner.import_batch_id,
        member_ids=group.member_ids,
        divergent=group.divergent,
    )


def project_ledger_entries(
    entries: Sequence[ConnectorTrackPlay],
) -> ProjectionResult:
    """Group + merge in one pass — the pipeline/rebuild entry point."""
    groups, stats = group_ledger_entries(entries)
    return ProjectionResult(
        groups=groups,
        plays=[merge_group(g) for g in groups],
        stats=stats,
    )


# Fallback when a row names no channel. Keyed on service alone — the pre-channel
# behaviour, kept because ``import_source`` is nullable and rows written before it
# was populated would otherwise lose every service-specific key (mbid, the
# Last.fm URLs, spotify_track_id) to the generic builder. The export builder is
# the right default for Spotify: it is the shape those legacy rows were written in.
# No "apple" entry: the service has no legacy null-``import_source`` rows (its
# importer always stamps ``apple_api``), and its registered builder IS the
# generic one this fallback would bottom out at.
_FALLBACK_CONTEXT_BUILDERS: Final[
    Mapping[str, Callable[[ConnectorTrackPlay], dict[str, JsonValue]]]
] = {
    "lastfm": _lastfm_context,
    "spotify": _spotify_context,
}


def build_play_context(entry: ConnectorTrackPlay) -> dict[str, JsonValue]:
    """The persisted play context for one observation, keyed by its channel.

    Unlike :func:`channel_for`, an unrecognised ``(service, import_source)`` does
    not raise: grouping must fail loud on an unranked channel, but a context is
    still recoverable without one. It falls back to the service-level builder
    (and only then to the generic one), so a row with a null or unknown
    ``import_source`` keeps its service-specific keys instead of silently
    dropping to a bare name/artist/album context.
    """
    spec = CHANNEL_SPECS.get((entry.service, entry.import_source or ""))
    if spec is not None:
        return spec.context_builder(entry)
    fallback = _FALLBACK_CONTEXT_BUILDERS.get(entry.service)
    return fallback(entry) if fallback is not None else _generic_context(entry)
