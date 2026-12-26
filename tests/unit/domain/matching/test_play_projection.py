"""Tests for the deterministic play-ledger projection.

Conventional cases pin the grouping/survivorship rules (findings §3-§7);
the hypothesis properties state the convergence guarantee itself — any
permutation of the same observation set projects to identical canonical
plays — as executable laws. These are the repo's first property-based tests.
"""

from datetime import UTC, datetime, timedelta
import random
from uuid import UUID

from attrs import evolve
from hypothesis import given, settings, strategies as st
import pytest

from src.domain.entities import ConnectorTrackPlay
from src.domain.matching.play_projection import (
    CHANNEL_SPECS,
    ISLAND_CONTINUATION_GAP_SECONDS,
    MAX_ISLAND_SPAN,
    MAX_NORMALIZED_START_SHIFT,
    START_SHIFT_MS_KEY,
    UnknownChannelError,
    channel_for,
    group_into_islands,
    group_ledger_entries,
    merge_group,
    normalized_start_time,
    project_ledger_entries,
)
from tests.fixtures import TEST_USER_ID, make_connector_play

_BASE = datetime(2024, 11, 5, 9, 0, 0, tzinfo=UTC)
_TRACK_A = UUID("00000000-0000-7000-8000-00000000000a")
_TRACK_B = UUID("00000000-0000-7000-8000-00000000000b")


def _lastfm_obs(
    *,
    played_at: datetime,
    track_id: UUID | None = _TRACK_A,
    artist: str = "Carwash",
    title: str = "Striptease",
    loved: bool = False,
) -> ConnectorTrackPlay:
    return make_connector_play(
        service="lastfm",
        artist_name=artist,
        track_name=title,
        played_at=played_at,
        ms_played=None,
        service_metadata={"loved": loved, "lastfm_track_url": "https://last.fm/x"},
        resolved_track_id=track_id,
        import_source="lastfm_api",
        import_batch_id="batch-lastfm",
        user_id=TEST_USER_ID,
    )


def _export_obs(
    *,
    ended_at: datetime,
    ms_played: int | None = 201_000,
    track_id: UUID | None = _TRACK_A,
    artist: str = "Carwash",
    title: str = "Striptease",
    reason_end: str | None = None,
) -> ConnectorTrackPlay:
    """One Spotify export record.

    ``reason_end`` is the export's own verdict on how the record ended, and the
    only thing that tells an interrupted listen from a repeat (v0.10.3 C9).
    Left unset by default so every case that does not speak to islands keeps
    testing the projection without one.
    """
    return make_connector_play(
        service="spotify",
        artist_name=artist,
        track_name=title,
        played_at=ended_at,
        ms_played=ms_played,
        service_metadata={
            "track_uri": "spotify:track:4iV5W9uYEdYUVa79Axb7Rh",
            "platform": "ios",
            "skipped": False,
            "reason_end": reason_end,
        },
        resolved_track_id=track_id,
        import_source="spotify_export",
        import_batch_id="batch-export",
        user_id=TEST_USER_ID,
    )


class TestChannelRegistry:
    def test_known_channels_resolve(self):
        assert channel_for(_lastfm_obs(played_at=_BASE)).name == "lastfm"
        assert channel_for(_export_obs(ended_at=_BASE)).name == "spotify_export"

    def test_unknown_channel_fails_loud(self):
        stray = make_connector_play(
            service="tidal",
            artist_name="A",
            track_name="B",
            played_at=_BASE,
            resolved_track_id=_TRACK_A,
            import_source="tidal_api",
            user_id=TEST_USER_ID,
        )
        with pytest.raises(UnknownChannelError, match="tidal"):
            channel_for(stray)

    def test_normalized_start_subtracts_ms_for_end_time_channels(self):
        export = _export_obs(ended_at=_BASE, ms_played=201_000)
        assert normalized_start_time(export, channel_for(export)) == _BASE - timedelta(
            milliseconds=201_000
        )
        scrobble = _lastfm_obs(played_at=_BASE)
        assert normalized_start_time(scrobble, channel_for(scrobble)) == _BASE

    def test_normalized_start_shift_clamps_to_fetch_margin(self):
        # A multi-hour ms_played (8h sleep/ambient track) must not shift the
        # start beyond the projection fetch margin, or the group would be
        # owned by no chunk and silently never projected.
        marathon = _export_obs(ended_at=_BASE, ms_played=8 * 60 * 60 * 1000)
        assert (
            normalized_start_time(marathon, channel_for(marathon))
            == _BASE - MAX_NORMALIZED_START_SHIFT
        )


class TestCrossChannelGrouping:
    def test_export_and_scrobble_of_same_listen_merge(self):
        start = _BASE
        scrobble = _lastfm_obs(played_at=start + timedelta(seconds=2))
        export = _export_obs(ended_at=start + timedelta(milliseconds=201_000))

        groups, stats = group_ledger_entries([scrobble, export])

        assert len(groups) == 1
        assert stats["resolution_divergence"] == 0
        merged = merge_group(groups[0])
        # Survivorship: export wins identity/provenance; lastfm (higher
        # timestamp_quality — true start) wins played_at; ms from export.
        assert merged.service == "spotify"
        assert merged.import_source == "spotify_export"
        assert merged.played_at == scrobble.played_at
        assert merged.ms_played == 201_000
        assert merged.source_services == ("spotify", "lastfm")
        assert merged.context is not None
        assert merged.context["platform"] == "ios"
        assert merged.context["merged_from_lastfm"]["loved"] is False

    def test_same_channel_skips_twenty_seconds_apart_never_merge(self):
        first = _lastfm_obs(played_at=_BASE)
        second = _lastfm_obs(played_at=_BASE + timedelta(seconds=20))

        groups, _ = group_ledger_entries([first, second])
        assert len(groups) == 2

    def test_one_to_one_nearest_assignment_keeps_skip_restarts_distinct(self):
        # Two scrobbles 25s apart, two exports whose normalized starts land
        # 1s after each scrobble — nearest-first one-to-one pairs them
        # (s1,e1) and (s2,e2), never both scrobbles onto one export.
        s1 = _lastfm_obs(played_at=_BASE)
        s2 = _lastfm_obs(played_at=_BASE + timedelta(seconds=25))
        e1 = _export_obs(ended_at=_BASE + timedelta(seconds=21), ms_played=20_000)
        e2 = _export_obs(ended_at=_BASE + timedelta(seconds=46), ms_played=20_000)

        groups, _ = group_ledger_entries([s1, s2, e1, e2])

        assert len(groups) == 2
        pairs = {frozenset(m.id for m in g.members) for g in groups}
        assert pairs == {frozenset({s1.id, e1.id}), frozenset({s2.id, e2.id})}

    def test_same_track_outside_tight_tolerance_stays_distinct(self):
        # ms_played present on the end-time member → the tight 30s tolerance
        # applies; normalized starts 60s apart must remain two events (a
        # restart after a minute is a second listen, not the same one).
        scrobble = _lastfm_obs(played_at=_BASE)
        export = _export_obs(
            ended_at=_BASE + timedelta(seconds=60) + timedelta(milliseconds=201_000),
            ms_played=201_000,
        )

        groups, _ = group_ledger_entries([scrobble, export])
        assert len(groups) == 2

    def test_fallback_tolerance_when_end_time_channel_lacks_ms(self):
        scrobble = _lastfm_obs(played_at=_BASE)
        # No ms_played: raw end time stands, 100s off — inside the 180s
        # fallback window, outside the 30s tight one.
        export = _export_obs(ended_at=_BASE + timedelta(seconds=100), ms_played=None)

        groups, _ = group_ledger_entries([scrobble, export])
        assert len(groups) == 1
        assert merge_group(groups[0]).ms_played is None


class TestSameChannelCollapse:
    def test_identical_ts_identifier_differing_ms_collapse_to_max(self):
        ended = _BASE
        keep = _export_obs(ended_at=ended, ms_played=201_000)
        drop = _export_obs(ended_at=ended, ms_played=150_000)

        result = project_ledger_entries([keep, drop])

        assert result.stats["same_channel_collapsed"] == 1
        assert len(result.plays) == 1
        play = result.plays[0]
        assert play.ms_played == 201_000
        # The absorbed sibling still contributes ledger membership.
        assert set(play.member_ids) == {keep.id, drop.id}

    @pytest.mark.parametrize("jitter_seconds", [1, 2, 3])
    def test_jittered_export_twin_with_identical_ms_collapses(
        self, jitter_seconds: int
    ):
        """C2: Spotify's export writes one play twice, a second or two apart.

        Byte-identical ms_played on the same track is the tell — two genuine
        plays cannot end that close together and have listened for exactly the
        same number of milliseconds.
        """
        first = _export_obs(ended_at=_BASE, ms_played=216_468)
        twin = _export_obs(
            ended_at=_BASE + timedelta(seconds=jitter_seconds), ms_played=216_468
        )

        result = project_ledger_entries([first, twin])

        assert result.stats["same_channel_collapsed"] == 1
        assert len(result.plays) == 1
        play = result.plays[0]
        assert play.ms_played == 216_468
        # The earliest stamp represents, so the canonical start does not drift.
        assert play.played_at == _BASE - timedelta(milliseconds=216_468)
        assert set(play.member_ids) == {first.id, twin.id}

    def test_repeat_play_of_the_same_track_stays_two_plays(self):
        """The bound that makes the jitter rule safe: two real plays run back
        to back, so their end stamps sit a whole listened duration apart."""
        first = _export_obs(ended_at=_BASE, ms_played=201_000)
        again = _export_obs(
            ended_at=_BASE + timedelta(milliseconds=201_000), ms_played=201_000
        )

        result = project_ledger_entries([first, again])

        assert result.stats["same_channel_collapsed"] == 0
        assert len(result.plays) == 2

    def test_differing_ms_played_seconds_apart_stays_two_plays(self):
        """Segments of an interrupted listen differ in ms_played (C9) — the
        duplicate rule must not swallow them into one."""
        first = _export_obs(ended_at=_BASE, ms_played=60_000)
        second = _export_obs(ended_at=_BASE + timedelta(seconds=2), ms_played=61_000)

        result = project_ledger_entries([first, second])

        assert result.stats["same_channel_collapsed"] == 0
        assert len(result.plays) == 2

    def test_tiny_plays_a_second_apart_stay_distinct(self):
        """A skip storm: identical sub-second ms_played, one second apart.

        The window is bounded by ms_played itself, so plays shorter than the
        jitter band are only ever collapsed on an exact instant.
        """
        first = _export_obs(ended_at=_BASE, ms_played=900)
        second = _export_obs(ended_at=_BASE + timedelta(seconds=1), ms_played=900)

        result = project_ledger_entries([first, second])

        assert result.stats["same_channel_collapsed"] == 0
        assert len(result.plays) == 2

    def test_jittered_collapse_is_permutation_invariant(self):
        """Three copies of one play, arriving in any order, are one play."""
        copies = [
            _export_obs(ended_at=_BASE + timedelta(seconds=offset), ms_played=216_468)
            for offset in (0, 1, 2)
        ]

        for permutation in ([2, 0, 1], [1, 2, 0], [0, 1, 2]):
            result = project_ledger_entries([copies[i] for i in permutation])
            assert result.stats["same_channel_collapsed"] == 2
            assert len(result.plays) == 1
            assert set(result.plays[0].member_ids) == {c.id for c in copies}

    def test_a_scrobble_pairs_with_the_surviving_representative(self):
        """The collapse happens before pairing, so the duplicate cannot steal
        the cross-channel match and leave a second canonical play behind."""
        ended = _BASE + timedelta(milliseconds=201_000)
        first = _export_obs(ended_at=ended, ms_played=201_000)
        twin = _export_obs(ended_at=ended + timedelta(seconds=1), ms_played=201_000)
        scrobble = _lastfm_obs(played_at=_BASE + timedelta(seconds=2))

        result = project_ledger_entries([first, twin, scrobble])

        assert len(result.plays) == 1
        assert set(result.plays[0].member_ids) == {first.id, twin.id, scrobble.id}


def _island(
    *,
    parts: tuple[int, ...],
    start: datetime = _BASE,
    reason_end: str = "endplay",
    title: str = "Striptease",
) -> list[ConnectorTrackPlay]:
    """Export records for one listen interrupted into ``parts`` fragments.

    Each fragment's playback begins exactly where the previous one stopped, so
    the records abut — which is what the ledger sees whether the listener was
    interrupted or restarted the track, hence the ``reason_end`` discriminator.
    """
    segments: list[ConnectorTrackPlay] = []
    for ms in parts:
        start += timedelta(milliseconds=ms)
        segments.append(
            _export_obs(
                ended_at=start, ms_played=ms, reason_end=reason_end, title=title
            )
        )
    return segments


class TestListeningIslands:
    """v0.10.3 C9 — the threshold judges a listen, and a listen is an island."""

    def test_an_interrupted_listen_is_one_play_carrying_its_whole_duration(self):
        """The defect this exists for: three fragments, each under the 50% bar,
        are one listen the user heard nearly all of."""
        segments = _island(parts=(60_000, 70_000, 65_000))

        result = project_ledger_entries(segments)

        assert len(result.plays) == 1
        play = result.plays[0]
        assert play.ms_played == 195_000
        # The canonical stamp is where the listen actually began.
        assert play.played_at == _BASE
        assert set(play.member_ids) == {s.id for s in segments}
        assert result.stats["listening_islands_merged"] == 2
        assert result.stats["same_channel_collapsed"] == 0

    def test_a_repeat_one_chain_stays_one_play_per_repeat(self):
        """Three back-to-back complete plays abut exactly like an interrupted
        listen does; the export's own completion verdict is what parts them."""
        chain = _island(parts=(201_000, 201_000, 201_000), reason_end="trackdone")

        result = project_ledger_entries(chain)

        assert len(result.plays) == 3
        assert result.stats["listening_islands_merged"] == 0
        assert [p.ms_played for p in result.plays] == [201_000] * 3

    def test_an_unattributed_end_reason_never_merges(self):
        """Silence is not a licence to merge: a channel that says nothing about
        completion cannot distinguish a resume from a replay, so it does not."""
        abutting = _island(parts=(60_000, 70_000))
        unattributed = [
            _export_obs(ended_at=s.played_at, ms_played=s.ms_played) for s in abutting
        ]

        result = project_ledger_entries(unattributed)

        assert len(result.plays) == 2
        assert result.stats["listening_islands_merged"] == 0

    def test_a_scrobble_pairs_with_the_consolidated_listen(self):
        """Last.fm stamps the listen's true start, which is the island's — not
        the start of whichever fragment happens to sit nearest."""
        segments = _island(parts=(60_000, 70_000, 65_000))
        scrobble = _lastfm_obs(played_at=_BASE + timedelta(seconds=2))

        result = project_ledger_entries([*segments, scrobble])

        assert len(result.plays) == 1
        play = result.plays[0]
        assert play.ms_played == 195_000
        assert set(play.member_ids) == {scrobble.id, *(s.id for s in segments)}

    @pytest.mark.parametrize("overshoot_seconds", [0, 1])
    def test_the_continuation_window_bounds_the_resume(self, overshoot_seconds: int):
        """A resume is immediate; a later play of the same track is a new listen."""
        first = _export_obs(
            ended_at=_BASE + timedelta(milliseconds=60_000),
            ms_played=60_000,
            reason_end="endplay",
        )
        resumed_after = timedelta(
            seconds=ISLAND_CONTINUATION_GAP_SECONDS + overshoot_seconds
        )
        later = _export_obs(
            ended_at=_BASE + timedelta(milliseconds=130_000) + resumed_after,
            ms_played=70_000,
            reason_end="endplay",
        )

        result = project_ledger_entries([first, later])

        assert len(result.plays) == (2 if overshoot_seconds else 1)

    def test_an_island_cannot_outrun_the_projection_fetch_margin(self):
        """The span bound is what keeps a chain from reaching past the window
        the owning chunk fetches — an unbounded island would go unprojected."""
        head_ms = int(MAX_ISLAND_SPAN.total_seconds() * 1000)
        first = _export_obs(
            ended_at=_BASE + timedelta(milliseconds=head_ms),
            ms_played=head_ms,
            reason_end="endplay",
        )
        tail = _export_obs(
            ended_at=_BASE + timedelta(milliseconds=head_ms + 1_000),
            ms_played=1_000,
            reason_end="endplay",
        )

        assert len(project_ledger_entries([first, tail]).plays) == 2


class TestIslandAndDuplicateBoundary:
    """The two same-channel rules answer different questions and must not
    borrow each other's cases (v0.10.3 C2 vs C9)."""

    def test_a_jittered_twin_is_a_duplicate_even_when_it_abuts(self):
        """Byte-identical ``ms_played`` seconds apart is one record written
        twice — never a fragment, whatever the end reason says."""
        first = _export_obs(ended_at=_BASE, ms_played=216_468, reason_end="endplay")
        twin = _export_obs(
            ended_at=_BASE + timedelta(seconds=1),
            ms_played=216_468,
            reason_end="endplay",
        )

        result = project_ledger_entries([first, twin])

        assert len(result.plays) == 1
        assert result.plays[0].ms_played == 216_468
        assert result.stats["same_channel_collapsed"] == 1
        assert result.stats["listening_islands_merged"] == 0

    def test_fragments_are_an_island_and_never_a_duplicate(self):
        segments = _island(parts=(60_000, 70_000))

        result = project_ledger_entries(segments)

        assert result.stats["same_channel_collapsed"] == 0
        assert result.stats["listening_islands_merged"] == 1

    def test_a_duplicated_fragment_is_counted_once_toward_the_listen(self):
        """The duplicate pass runs first for exactly this reason — a surviving
        twin would inflate the listen's duration by a whole fragment."""
        first, second = _island(parts=(60_000, 70_000))
        twin = _export_obs(
            ended_at=first.played_at + timedelta(seconds=1),
            ms_played=60_000,
            reason_end="endplay",
        )

        result = project_ledger_entries([first, twin, second])

        assert len(result.plays) == 1
        play = result.plays[0]
        assert play.ms_played == 130_000
        assert set(play.member_ids) == {first.id, twin.id, second.id}
        assert result.stats["same_channel_collapsed"] == 1
        assert result.stats["listening_islands_merged"] == 1


class TestTheImportersViewOfTheSameCollapse:
    """``group_into_islands`` is what an importer judges its 50% rule against,
    so it has to reach the projection's answer on the same rows."""

    def test_a_jittered_twin_never_inflates_the_listens_time(self):
        """The twin's gap to its original is ``delta - ms_played`` — deeply
        negative for a short fragment, hence inside the continuation window.
        Islanding raw rows chained them and counted the fragment twice."""
        first = _export_obs(ended_at=_BASE, ms_played=30_000, reason_end="endplay")
        twin = _export_obs(
            ended_at=_BASE + timedelta(seconds=1),
            ms_played=30_000,
            reason_end="endplay",
        )

        islands = group_into_islands([first, twin])

        assert len(islands) == 1
        assert islands[0].representative.ms_played == 30_000
        # Both rows still belong to the listen: the importer admits or drops
        # them together, whichever way the threshold falls.
        assert set(islands[0].member_ids) == {first.id, twin.id}

    def test_the_listens_time_is_the_projections(self):
        segments = _island(parts=(60_000, 70_000))

        islands = group_into_islands(segments)

        assert [i.representative.ms_played for i in islands] == [130_000]
        assert set(islands[0].member_ids) == {s.id for s in segments}

    def test_an_unregistered_channels_records_come_back_as_singletons(self):
        """An importer holds raw rows whose ``import_source`` the registry may
        not name yet; the projection's own call still refuses them."""
        abutting = [
            evolve(obs, import_source="TEST_unregistered")
            for obs in _island(parts=(60_000, 70_000))
        ]

        assert len(group_into_islands(abutting)) == 2
        with pytest.raises(UnknownChannelError):
            _ = group_ledger_entries(abutting)


class TestResolutionDivergenceBridge:
    def test_bridge_unions_equal_normalized_identity_across_track_ids(self):
        scrobble = _lastfm_obs(
            played_at=_BASE, track_id=_TRACK_B, artist="carwash", title="striptease"
        )
        export = _export_obs(
            ended_at=_BASE + timedelta(milliseconds=201_000), track_id=_TRACK_A
        )

        result = project_ledger_entries([scrobble, export])

        assert result.stats["resolution_divergence"] == 1
        assert len(result.plays) == 1
        play = result.plays[0]
        assert play.divergent
        # Winner (export, priority 0) supplies the canonical track id.
        assert play.track_id == _TRACK_A

    def test_bridge_requires_exact_normalized_equality(self):
        scrobble = _lastfm_obs(
            played_at=_BASE, track_id=_TRACK_B, title="Striptease (Live)"
        )
        export = _export_obs(
            ended_at=_BASE + timedelta(milliseconds=201_000), track_id=_TRACK_A
        )

        groups, stats = group_ledger_entries([scrobble, export])
        assert len(groups) == 2
        assert stats["resolution_divergence"] == 0


# --------------------------------------------------------------------------- #
# Convergence laws (hypothesis).                                              #
# --------------------------------------------------------------------------- #


@st.composite
def _observation_sets(draw: st.DrawFn) -> tuple[list[ConnectorTrackPlay], int]:
    """Listening events observed by a random subset of channels with jitter.

    Events are spaced far enough apart (≥ 8 min > 2x fallback tolerance) that
    the ground truth is unambiguous; within an event, observations jitter
    ±5s around the true start (findings §3's alignment band). An export
    observation may also arrive twice, a second or two apart with identical
    ms_played — the upstream duplicate class (v0.10.3 C2) — and may itself be
    written as several abutting fragments of one interrupted listen (C9).

    Returns the observations paired with the number of events they describe.
    """
    entries: list[ConnectorTrackPlay] = []
    event_count = draw(st.integers(min_value=1, max_value=6))
    for event_index in range(event_count):
        start = _BASE + timedelta(seconds=event_index * 480)
        track_id = UUID(int=(0x8000 | event_index), version=7)
        channels = draw(
            st.sets(
                st.sampled_from(["lastfm", "spotify_export", "spotify_api"]),
                min_size=1,
                max_size=3,
            )
        )
        jitter = draw(st.integers(min_value=-5, max_value=5))
        ms_played = draw(st.integers(min_value=30_000, max_value=300_000))
        duplicate_jitter = draw(st.integers(min_value=0, max_value=3))
        fragments = draw(st.integers(min_value=1, max_value=3))
        if "lastfm" in channels:
            entries.append(
                _lastfm_obs(
                    played_at=start + timedelta(seconds=jitter),
                    track_id=track_id,
                    title=f"Song {event_index}",
                )
            )
        if "spotify_export" in channels:
            # Fragments abut and are all declared incomplete, so they describe
            # one interrupted listen of exactly ``ms_played`` in total.
            part = ms_played // fragments
            parts = [part] * (fragments - 1) + [ms_played - part * (fragments - 1)]
            ended_at = start
            for part_ms in parts:
                ended_at += timedelta(milliseconds=part_ms)
                entries.append(
                    _export_obs(
                        ended_at=ended_at,
                        ms_played=part_ms,
                        track_id=track_id,
                        title=f"Song {event_index}",
                        reason_end="endplay" if fragments > 1 else None,
                    )
                )
            if duplicate_jitter:
                entries.append(
                    _export_obs(
                        ended_at=ended_at + timedelta(seconds=duplicate_jitter),
                        ms_played=parts[-1],
                        track_id=track_id,
                        title=f"Song {event_index}",
                        reason_end="endplay" if fragments > 1 else None,
                    )
                )
        if "spotify_api" in channels:
            entries.append(
                _api_obs(
                    ended_at=start + timedelta(milliseconds=ms_played),
                    start_shift_ms=ms_played,
                    track_id=track_id,
                    title=f"Song {event_index}",
                )
            )
    return entries, event_count


class TestConvergenceLaws:
    @settings(max_examples=60, deadline=None)
    @given(observations=_observation_sets(), seed=st.integers())
    def test_permutation_invariance(
        self, observations: tuple[list[ConnectorTrackPlay], int], seed: int
    ):
        """Any arrival order of the same observation set → identical plays."""
        entries, _ = observations
        shuffled = list(entries)
        random.Random(seed).shuffle(shuffled)

        assert (
            project_ledger_entries(shuffled).plays
            == project_ledger_entries(entries).plays
        )

    @settings(max_examples=60, deadline=None)
    @given(observations=_observation_sets())
    def test_projection_is_deterministic(
        self, observations: tuple[list[ConnectorTrackPlay], int]
    ):
        entries, _ = observations
        first = project_ledger_entries(entries)
        second = project_ledger_entries(entries)
        assert first.plays == second.plays
        assert first.stats == second.stats

    @settings(max_examples=60, deadline=None)
    @given(observations=_observation_sets())
    def test_groups_never_mix_same_channel_observations(
        self, observations: tuple[list[ConnectorTrackPlay], int]
    ):
        """One observation per channel per event — skip-restarts stay distinct."""
        entries, _ = observations
        groups, _stats = group_ledger_entries(entries)
        for group in groups:
            names = [channel_for(member).name for member in group.members]
            assert len(names) == len(set(names))

    @settings(max_examples=60, deadline=None)
    @given(observations=_observation_sets())
    def test_one_canonical_play_per_listening_event(
        self, observations: tuple[list[ConnectorTrackPlay], int]
    ):
        """However many channels saw it, and however often a channel wrote it
        down, one listen is one play."""
        entries, event_count = observations
        assert len(project_ledger_entries(entries).plays) == event_count

    @settings(max_examples=60, deadline=None)
    @given(observations=_observation_sets())
    def test_every_observation_lands_in_exactly_one_group(
        self, observations: tuple[list[ConnectorTrackPlay], int]
    ):
        entries, _ = observations
        groups, _stats = group_ledger_entries(entries)
        covered = [
            pid
            for g in groups
            for pid in (
                *(m.id for m in g.members),
                *(a.id for a in g.absorbed),
                *(s.id for s in g.segments),
            )
        ]
        assert sorted(covered) == sorted(e.id for e in entries)


def _api_obs(
    *,
    ended_at: datetime,
    track_id: UUID | None = _TRACK_A,
    artist: str = "Carwash",
    title: str = "Striptease",
    start_shift_ms: int | None = 201_000,
) -> ConnectorTrackPlay:
    """A spotify_api observation — strong identity, no ms_played (v0.10.1).

    ``played_at`` stamps the END of the play (v0.10.3 C1). The importer stamps
    the derived END→START shift only for plays it can show ran in full;
    ``start_shift_ms=None`` is the other case (a truncated play, or a row
    written before calibration).
    """
    shift = {START_SHIFT_MS_KEY: start_shift_ms} if start_shift_ms is not None else {}
    return make_connector_play(
        service="spotify",
        artist_name=artist,
        track_name=title,
        played_at=ended_at,
        ms_played=None,
        service_metadata={
            "track_uri": "spotify:track:4iV5W9uYEdYUVa79Axb7Rh",
            "duration_ms": 201_000,
            "context_type": "playlist",
            "context_uri": "spotify:playlist:p1",
            **shift,
        },
        resolved_track_id=track_id,
        import_source="spotify_api",
        import_batch_id="batch-api",
        user_id=TEST_USER_ID,
    )


class TestSpotifyApiChannel:
    """v0.10.1's acceptance of v0.10.0's zero-new-dedup-code claim.

    The recently-played channel was registered in v0.10.0 and never fed. These
    pin that feeding it needs no merge code of its own.
    """

    def test_one_listen_observed_by_all_three_channels_is_one_play(self):
        """Export + API + Last.fm of the same listen collapse to a single play.

        This is the user-visible promise: connecting a live poller and later
        uploading a GDPR export deepens the play, it does not triple-count it.
        """
        start = _BASE
        ended = start + timedelta(milliseconds=201_000)
        entries = [
            _export_obs(ended_at=ended),
            _api_obs(ended_at=ended),
            _lastfm_obs(played_at=start + timedelta(seconds=3)),
        ]

        groups, _stats = group_ledger_entries(entries)

        assert len(groups) == 1
        merged = merge_group(groups[0])
        assert set(merged.source_services) == {"spotify", "lastfm"}
        # The export wins ms_played (it is the only channel that observes it);
        # the API contributes identity, Last.fm the true start.
        assert merged.ms_played == 201_000
        assert "merged_from_spotify_api" in merged.context
        assert merged.context["merged_from_spotify_api"]["context_type"] == "playlist"

    @pytest.mark.parametrize("observe", [_export_obs, _api_obs])
    def test_a_play_names_its_spotify_song(self, observe):
        """``track_plays.context`` stores the song under these names."""
        groups, _stats = group_ledger_entries([observe(ended_at=_BASE)])

        context = merge_group(groups[0]).context

        assert context["spotify_track_uri"] == "spotify:track:4iV5W9uYEdYUVa79Axb7Rh"
        assert context["spotify_track_id"] == "4iV5W9uYEdYUVa79Axb7Rh"

    def test_stamped_shift_normalizes_the_end_stamp_back_to_the_start(self):
        """C1: the correction is ledger data, read through the existing seam."""
        ended = _BASE + timedelta(milliseconds=201_000)
        api = _api_obs(ended_at=ended)

        assert normalized_start_time(api, channel_for(api)) == _BASE

    def test_api_play_alone_projects_without_ms_played(self):
        """Before any export arrives, the API observation stands on its own."""
        ended = _BASE + timedelta(milliseconds=201_000)
        groups, _stats = group_ledger_entries([_api_obs(ended_at=ended)])

        merged = merge_group(groups[0])
        assert merged.played_at == _BASE
        assert merged.ms_played is None
        assert merged.source_services == ("spotify",)

    def test_unstamped_api_play_keeps_its_raw_timestamp(self):
        """A play the importer could not show ran in full is left uncorrected.

        Shifting it by the track's length would move it further from the truth
        than leaving it alone; the wide pairing tolerance covers the residual.
        """
        api = _api_obs(ended_at=_BASE, start_shift_ms=None)

        assert normalized_start_time(api, channel_for(api)) == _BASE
        assert merge_group(group_ledger_entries([api])[0][0]).played_at == _BASE

    def test_a_re_polled_api_play_is_one_play(self):
        """Re-polling the boundary play must not create a second canonical play.

        The overlapping poll writes the same play again: a second ledger row
        with the same stamp and no ms_played. The same-instant rule folds it.
        """
        first = _api_obs(ended_at=_BASE)
        again = _api_obs(ended_at=_BASE)

        result = project_ledger_entries([first, again])

        assert len(result.plays) == 1
        assert result.stats["same_channel_collapsed"] == 1
        assert set(result.plays[0].member_ids) == {first.id, again.id}


class TestSpotifyApiToleranceBoundary:
    """The calibrated channel's pairing window (v0.10.3 C1).

    With the END→START shift on the ledger the channel pairs at the tight 30s
    tolerance like any other normalizable observation; only an observation that
    could not be normalized still falls back to the wide window.
    """

    def test_normalized_api_play_pairs_with_a_scrobble_seconds_away(self):
        ended = _BASE + timedelta(milliseconds=201_000)
        entries = [
            _api_obs(ended_at=ended),
            _lastfm_obs(played_at=_BASE + timedelta(seconds=4)),
        ]

        groups, _stats = group_ledger_entries(entries)

        assert len(groups) == 1

    @pytest.mark.parametrize("gap_seconds", [31, 90, 179])
    def test_gap_beyond_the_tight_tolerance_stays_two_plays(self, gap_seconds: int):
        """The 31-179s band: inside the old fallback window, outside the real one.

        Before calibration these merged on a 180s override — a scrobble up to
        three minutes from an API play was assumed to be the same listen. Now
        they are what they look like: two listens.
        """
        ended = _BASE + timedelta(milliseconds=201_000)
        entries = [
            _api_obs(ended_at=ended),
            _lastfm_obs(played_at=_BASE + timedelta(seconds=gap_seconds)),
        ]

        groups, _stats = group_ledger_entries(entries)

        assert len(groups) == 2

    def test_unnormalizable_api_play_still_pairs_at_the_wide_tolerance(self):
        """Legacy and truncated rows keep the pre-calibration behaviour."""
        entries = [
            _api_obs(ended_at=_BASE, start_shift_ms=None),
            _lastfm_obs(played_at=_BASE + timedelta(seconds=90)),
        ]

        groups, _stats = group_ledger_entries(entries)

        assert len(groups) == 1


def _apple_obs(
    *,
    played_at: datetime,
    track_id: UUID | None = _TRACK_A,
    artist: str = "Carwash",
    title: str = "Striptease",
    song_id: str = "1440857781",
    gap: timedelta = timedelta(hours=2),
) -> ConnectorTrackPlay:
    """One Apple recently-played observation.

    ``played_at`` is a poll-window midpoint, not an observed time — the feed
    carries no timestamps, so the importer stamps the midpoint of the interval
    the play must have happened in, and writes half that ``gap`` beside it.
    """
    return make_connector_play(
        service="apple",
        artist_name=artist,
        track_name=title,
        played_at=played_at,
        ms_played=None,
        service_metadata={
            "song_id": song_id,
            "time_error_ms": int(gap.total_seconds() * 500),
        },
        resolved_track_id=track_id,
        import_source="apple_api",
        import_batch_id="batch-apple",
        user_id=TEST_USER_ID,
    )


class TestAppleApiChannel:
    """The v0.11.x play channel: presence evidence with midpoint timestamps.

    Apple's feed says WHAT played but never WHEN, so the channel may create a
    play no other channel saw but must never win a timestamp from one that
    observed the clock — priority below every existing channel, timestamp
    quality at the floor, pairing within half the gap between two polls.
    """

    def test_channel_registered_with_floor_quality_and_wide_tolerance(self):
        spec = CHANNEL_SPECS["apple", "apple_api"]

        assert spec.name == "apple_api"
        assert spec.priority == 4
        assert spec.time_semantics == "start"
        assert spec.timestamp_quality == 0
        assert spec.timed is False
        # No completion vocabulary: islands must never consolidate here, or an
        # interrupted-and-resumed listen would be guessed into one play.
        assert spec.completion_signal is None
        # Strictly below every other channel on both ranks — presence may
        # create a play; it must never outrank an observed field.
        others = [s for k, s in CHANNEL_SPECS.items() if k != ("apple", "apple_api")]
        assert all(spec.priority > other.priority for other in others)
        assert all(spec.timestamp_quality < other.timestamp_quality for other in others)

    def test_apple_midpoint_and_scrobble_minutes_apart_are_one_listen(self):
        """A midpoint can sit far from the true start."""
        scrobble = _lastfm_obs(played_at=_BASE)
        apple = _apple_obs(played_at=_BASE + timedelta(minutes=12))

        groups, _stats = group_ledger_entries([scrobble, apple])

        assert len(groups) == 1
        assert {m.id for m in groups[0].members} == {scrobble.id, apple.id}

    def test_survivorship_keeps_the_observed_timestamp(self):
        """Quality 3 (Last.fm true start) beats 0 (midpoint guess)."""
        scrobble = _lastfm_obs(played_at=_BASE)
        apple = _apple_obs(played_at=_BASE + timedelta(minutes=12))

        groups, _stats = group_ledger_entries([scrobble, apple])
        merged = merge_group(groups[0])

        assert merged.played_at == scrobble.played_at
        # Priority 3 < 4: Last.fm also wins identity/provenance, and the apple
        # observation's context nests under its channel name.
        assert merged.service == "lastfm"
        assert merged.context is not None
        assert "merged_from_apple_api" in merged.context

    def test_two_apple_observations_of_one_track_never_merge_with_each_other(self):
        """The one-observation-per-channel invariant holds at the wide tolerance.

        Cross-channel pairing never proposes a same-channel pair, so two apple
        midpoints 12 minutes apart — same track, well inside the gap —
        stay two events: they came from two polls, hence two listens.
        """
        first = _apple_obs(played_at=_BASE)
        second = _apple_obs(played_at=_BASE + timedelta(minutes=12))

        groups, _stats = group_ledger_entries([first, second])

        assert len(groups) == 2

    def test_apple_alone_projects_at_its_midpoint(self):
        """The channel's whole point: a play nobody else observed still lands."""
        apple = _apple_obs(played_at=_BASE)

        groups, _stats = group_ledger_entries([apple])
        merged = merge_group(groups[0])

        assert merged.played_at == _BASE
        assert merged.ms_played is None
        assert merged.source_services == ("apple",)

    @pytest.mark.parametrize(
        ("gap", "minutes", "plays"),
        [
            # The last poll was two hours ago: the play can be 55 minutes off.
            (timedelta(hours=2), 55, 1),
            (timedelta(minutes=30), 55, 2),
            (timedelta(hours=2), 65, 2),
            # A gap of days says too little to join plays that are hours apart.
            (timedelta(days=3), 105, 1),
            (timedelta(days=3), 106, 2),
        ],
    )
    def test_a_guess_pairs_as_far_as_it_can_be_wrong(
        self, gap: timedelta, minutes: int, plays: int
    ):
        scrobble = _lastfm_obs(played_at=_BASE)
        for direction in (1, -1):
            apple = _apple_obs(
                played_at=_BASE + direction * timedelta(minutes=minutes), gap=gap
            )

            groups, _stats = group_ledger_entries([scrobble, apple])

            assert len(groups) == plays

    def test_two_listens_around_one_guess_stay_two(self):
        """It joins the nearer one, whichever services saw them.

        Two listens that two other services saw, one each, share no channel, so
        only the rule that a guess joins one event keeps them apart.
        """
        near = _BASE + timedelta(minutes=95)
        for second in (
            _lastfm_obs(played_at=near),
            _export_obs(ended_at=near + timedelta(seconds=201)),
        ):
            first = _lastfm_obs(played_at=_BASE)
            apple = _apple_obs(played_at=_BASE + timedelta(minutes=50))

            groups, _stats = group_ledger_entries([first, second, apple])

            assert {frozenset(m.id for m in g.members) for g in groups} == {
                frozenset({first.id}),
                frozenset({second.id, apple.id}),
            }

    def test_a_guess_does_not_part_two_records_of_one_listen(self):
        scrobble = _lastfm_obs(played_at=_BASE)
        export = _export_obs(ended_at=_BASE + timedelta(seconds=221))
        apple = _apple_obs(played_at=_BASE + timedelta(seconds=10))

        groups, _stats = group_ledger_entries([scrobble, export, apple])

        assert len(groups) == 1

    def test_the_error_is_not_part_of_the_plays_context(self):
        [play] = project_ledger_entries([_apple_obs(played_at=_BASE)]).plays

        assert play.context is not None
        assert "time_error_ms" not in play.context
