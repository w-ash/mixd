"""Tests for TidalInwardResolver — conservative ISRC-only track minting.

Validates what is Tidal's own: the ``replacement`` successor path (primary on
the successor id, stale secondary on the requested id, ``substituted`` event
through the shared seam — Tidal is the first ``SuccessorHook`` implementor) and
a dead sign-in. The cases that every service shares are in
``tests/integration/test_connector_contracts.py``.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.domain.exceptions import (
    ConnectorActionRequiredError,
    ConnectorAuthRequiredError,
    ConnectorInstanceError,
)
from src.domain.repositories.connector import ConnectorMappingSpec
from src.infrastructure.connectors.tidal.client import TIDAL_COUNTRY_CODE
from src.infrastructure.connectors.tidal.inward_resolver import TidalInwardResolver
from tests.fixtures import (
    attach_match_review_repo,
    attach_minting,
    attach_resolution_recorder,
    make_tidal_track_document,
    make_track,
)


def _make_uow():
    """UoW mock with track/connector repos and a permissive recorder wired."""
    uow = MagicMock()
    recorder = attach_resolution_recorder(uow)
    _ = attach_match_review_repo(uow)
    _ = attach_minting(uow)

    track_repo = AsyncMock()
    track_repo.find_tracks_by_isrcs.return_value = {}
    track_repo.find_tracks_by_title_artist.return_value = {}
    track_repo.save_track.return_value = make_track(1)

    async def _save_tracks(tracks):
        return [await track_repo.save_track(track) for track in tracks]

    track_repo.save_tracks.side_effect = _save_tracks
    uow.get_track_repository.return_value = track_repo

    connector_repo = AsyncMock()
    connector_repo.find_tracks_by_connectors.return_value = {}
    uow.get_connector_repository.return_value = connector_repo
    return uow, track_repo, connector_repo, recorder


def _make_resolver(documents_by_id=None):
    """Resolver over a mocked client answering ``get_track`` per id."""
    client = AsyncMock()
    documents_by_id = documents_by_id or {}

    async def _get_track(track_id: str, country_code: str):
        assert country_code == TIDAL_COUNTRY_CODE
        return documents_by_id.get(track_id)

    client.get_track.side_effect = _get_track
    return TidalInwardResolver(client=client), client


def _mapping_specs(connector_repo) -> list[ConnectorMappingSpec]:
    return [
        spec
        for c in connector_repo.map_tracks_to_connectors.call_args_list
        for spec in c.args[0]
    ]


def _substituted_events(recorder):
    return [
        d
        for c in recorder.record.await_args_list
        for d in c.args[0]
        if d.event_type == "substituted"
    ]


class TestConnectorContract:
    def test_normalize_id_strips(self):
        resolver, _ = _make_resolver()
        assert resolver._normalize_id("  12345 ") == "12345"


class TestAuthFailure:
    @pytest.mark.parametrize(
        "refusal", [ConnectorAuthRequiredError, ConnectorInstanceError]
    )
    async def test_a_refusal_propagates_bare_not_as_an_exception_group(
        self, refusal: type[ConnectorActionRequiredError]
    ):
        """The fan-out must not hide the typed error inside an ExceptionGroup.

        The error handlers and the CLI's reconnect prompt are keyed on the
        exception type, so a grouped error reads as an unhandled 500.
        """
        client = AsyncMock()

        async def _get_track(track_id: str, country_code: str):
            raise refusal("tidal")

        client.get_track.side_effect = _get_track
        resolver = TidalInwardResolver(client=client)
        uow, _, _, _ = _make_uow()

        with pytest.raises(refusal):
            _ = await resolver.resolve_to_canonical_tracks(
                ["101", "102", "103"], uow, user_id="test-user"
            )


class TestReplacementSuccessor:
    async def test_dead_id_with_replacement_resolves_the_successor(self):
        """Successor primary + stale secondary + substituted event, via the
        shared seam."""
        dead = make_tidal_track_document(
            track_id="old101", isrc=None, replacement_id="new202"
        )
        successor = make_tidal_track_document(track_id="new202", isrc="USUM72309818")
        resolver, _ = _make_resolver({"old101": dead, "new202": successor})
        uow, track_repo, connector_repo, recorder = _make_uow()

        result, metrics = await resolver.resolve_to_canonical_tracks(
            ["old101"], uow, user_id="test-user"
        )

        assert "old101" in result
        assert metrics.created == 1
        # The canonical carries the successor id as its tidal identifier.
        saved = track_repo.save_track.await_args.args[0]
        assert saved.connector_track_identifiers["tidal"] == "new202"

        specs = _mapping_specs(connector_repo)
        assert len(specs) == 2
        primary = next(s for s in specs if s.primary)
        secondary = next(s for s in specs if not s.primary)
        assert primary.connector_id == "new202"
        assert primary.match_method == "direct_import"
        assert secondary.connector_id == "old101"
        assert secondary.match_method == "direct_import_stale_id"

        # The substitution rode the shared helper: recorded against the
        # requested id, with the exact three-key payload the seam emits.
        recorder.connector_track_ids.assert_awaited_once_with(
            ["old101"], connector_name="tidal"
        )
        events = _substituted_events(recorder)
        assert len(events) == 1
        event = events[0]
        assert event.connector_name == "tidal"
        assert set(event.payload) == {"requested_id", "returned_id", "detection"}
        assert event.payload["requested_id"] == "old101"
        assert event.payload["returned_id"] == "new202"
        assert event.payload["detection"] == "replacement_pointer"
        assert event.track_id == result["old101"].id

        # No backoff for a substituted id — it resolved.
        recorder.remember_no_match.assert_not_awaited()

    async def test_a_successor_already_mapped_only_caches_the_dead_id(self):
        """The successor's live mapping is left exactly as it is.

        Re-asserting it under this write's label would supersede the mapping
        that already describes the track, and the cache alias the dead id
        owes derives its ``*_STALE_ID`` method from that label.
        """
        dead = make_tidal_track_document(
            track_id="old101", isrc=None, replacement_id="new202"
        )
        successor = make_tidal_track_document(track_id="new202", isrc="USUM72309818")
        resolver, _ = _make_resolver({"old101": dead, "new202": successor})
        uow, track_repo, connector_repo, _recorder = _make_uow()
        owner = make_track(7, title="Already Mapped")

        async def _find(connections, *, user_id, with_credits):
            _ = user_id
            return {
                (connector, cid): owner
                for connector, cid in connections
                if cid == "new202"
            }

        connector_repo.find_tracks_by_connectors.side_effect = _find

        result, _metrics = await resolver.resolve_to_canonical_tracks(
            ["old101"], uow, user_id="test-user"
        )

        assert result["old101"].id == owner.id
        # No canonical is minted: the chunk's save carries nothing.
        track_repo.save_track.assert_not_called()

        specs = _mapping_specs(connector_repo)
        assert len(specs) == 1
        assert specs[0].connector_id == "old101"
        assert specs[0].match_method == "direct_import_stale_id"
        assert specs[0].primary is False

    async def test_two_dead_ids_sharing_one_successor_fan_in_to_one_canonical(self):
        """Duplicate-successor fan-in: ONE canonical create, two stale
        secondaries, two substituted events. Two dead ids sharing a
        replacement must never plan two canonical payloads for the same
        current id — that trips ``save_tracks``' duplicate-identity
        caller-bug warning and mints a duplicate canonical."""
        dead_a = make_tidal_track_document(
            track_id="old101", isrc=None, replacement_id="new202"
        )
        dead_b = make_tidal_track_document(
            track_id="old102", isrc=None, replacement_id="new202"
        )
        successor = make_tidal_track_document(track_id="new202", isrc="USUM72309818")
        resolver, _ = _make_resolver({
            "old101": dead_a,
            "old102": dead_b,
            "new202": successor,
        })
        uow, track_repo, connector_repo, recorder = _make_uow()

        result, _metrics = await resolver.resolve_to_canonical_tracks(
            ["old101", "old102"], uow, user_id="test-user"
        )

        assert set(result) == {"old101", "old102"}
        # One create for the shared successor — both requested ids fan in.
        assert track_repo.save_tracks.await_count == 1
        [payloads] = track_repo.save_tracks.await_args.args
        assert len(payloads) == 1
        assert result["old101"] is result["old102"]

        specs = _mapping_specs(connector_repo)
        assert len(specs) == 3
        primaries = [s for s in specs if s.primary]
        assert [s.connector_id for s in primaries] == ["new202"]
        stale_ids = sorted(s.connector_id for s in specs if not s.primary)
        assert stale_ids == ["old101", "old102"]

        events = _substituted_events(recorder)
        assert {e.payload["requested_id"] for e in events} == {"old101", "old102"}
        assert all(e.payload["returned_id"] == "new202" for e in events)
        # Both ids resolved — nothing lands on the backoff clock.
        recorder.remember_no_match.assert_not_awaited()

    async def test_successor_isrc_reuse_maps_isrc_match_with_stale_secondary(self):
        """Successor's ISRC held by an existing canonical → primary reuse on
        the successor id, ISRC stale secondary on the requested id."""
        existing = make_track(7, title="Held Song")
        dead = make_tidal_track_document(
            track_id="old101", isrc=None, replacement_id="new202"
        )
        successor = make_tidal_track_document(track_id="new202", isrc="USUM72309818")
        resolver, _ = _make_resolver({"old101": dead, "new202": successor})
        uow, track_repo, connector_repo, recorder = _make_uow()
        track_repo.find_tracks_by_isrcs.return_value = {"USUM72309818": existing}

        result, _ = await resolver.resolve_to_canonical_tracks(
            ["old101"], uow, user_id="test-user"
        )

        assert result["old101"].id == existing.id
        track_repo.save_track.assert_not_awaited()
        specs = _mapping_specs(connector_repo)
        primary = next(s for s in specs if s.primary)
        secondary = next(s for s in specs if not s.primary)
        assert primary.connector_id == "new202"
        assert primary.match_method == "isrc_match"
        assert secondary.connector_id == "old101"
        assert secondary.match_method == "isrc_match_stale_id"
        assert len(_substituted_events(recorder)) == 1

    async def test_successor_without_isrc_backs_off_the_requested_id(self):
        """A successor the conservative contract cannot mint → no event, no
        mapping, requested id on the backoff clock."""
        dead = make_tidal_track_document(
            track_id="old101", isrc=None, replacement_id="new202"
        )
        successor = make_tidal_track_document(track_id="new202", isrc=None)
        resolver, _ = _make_resolver({"old101": dead, "new202": successor})
        uow, track_repo, _, recorder = _make_uow()

        result, metrics = await resolver.resolve_to_canonical_tracks(
            ["old101"], uow, user_id="test-user"
        )

        assert result == {}
        assert metrics.failed == 1
        track_repo.save_track.assert_not_awaited()
        assert _substituted_events(recorder) == []
        sides = recorder.remember_no_match.await_args.args[0]
        assert [s.identifier for s in sides] == ["old101"]

    async def test_resolve_successors_consults_the_replacement_pointer(self):
        """The SuccessorHook consult: assertions only for ids Tidal asserts a
        successor for; misses absent from the mapping."""
        dead = make_tidal_track_document(
            track_id="old101", isrc=None, replacement_id="new202"
        )
        resolver, _ = _make_resolver({"old101": dead})

        assertions = await resolver.resolve_successors(["old101", "gone404"])

        assert set(assertions) == {"old101"}
        assertion = assertions["old101"]
        assert assertion.requested_id == "old101"
        assert assertion.returned_id == "new202"
        assert assertion.detection == "replacement_pointer"
