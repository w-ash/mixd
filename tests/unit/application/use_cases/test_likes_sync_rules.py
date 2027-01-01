"""No like is left behind for good, whatever the service does.

Hypothesis makes up a service and a history of runs. The service fails, cuts its list
short, answers nothing or refuses songs; the runs have limits.
"""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Literal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

from attrs import define, evolve, field
from hypothesis import given, settings, strategies as st
from structlog.testing import capture_logs

from src.application.use_cases.export_likes import (
    ExportLikesCommand,
    ExportLikesUseCase,
)
from src.application.use_cases.import_likes import (
    ImportLikesCommand,
    ImportLikesUseCase,
)
from src.domain.entities import (
    ConnectorTrack,
    OperationResult,
    SyncCheckpoint,
    Track,
    TrackLike,
)
from src.domain.entities.connector import Connection, LikeTraits
from src.domain.entities.likes import LikedSong, LikeResult, LikesPage
from src.domain.entities.operations import SyncKind
from src.domain.entities.preference import TrackPreference
from tests.fixtures import (
    TEST_USER_ID,
    make_connector_track,
    make_mock_connector_provider,
    make_mock_uow,
    make_track,
)

_START = datetime(2026, 1, 1, tzinfo=UTC)

type _Trouble = Literal["none", "first try", "every try", "unreadable"]


@cache
def _mock_uow() -> MagicMock:
    """One for all worlds: building it takes longer than a run."""
    return make_mock_uow(connector_provider=make_mock_connector_provider())


def _wire(connector: object, kind: SyncKind) -> tuple[MagicMock, list[SyncCheckpoint]]:
    """A UoW whose connector is ``connector`` and that keeps its checkpoint."""
    uow = _mock_uow()
    provider = uow.get_service_connector_provider()
    provider.get_connector.return_value = connector
    provider.describe.return_value = evolve(
        provider.describe.return_value,
        capabilities=frozenset({"likes_import", "likes_export"}),
        likes=LikeTraits(means="yah", newest_first=True),
    )
    uow.get_connection_provider().connection = AsyncMock(
        return_value=Connection(state="usable", account_id="thom")
    )
    stored = [SyncCheckpoint(user_id=TEST_USER_ID, service="spotify", entity_type=kind)]

    async def load(**_: object) -> SyncCheckpoint:
        return stored[-1]

    async def save(checkpoint: SyncCheckpoint) -> SyncCheckpoint:
        stored.append(checkpoint)
        return checkpoint

    checkpoints = uow.get_checkpoint_repository()
    checkpoints.get_or_create_sync_checkpoint.side_effect = load
    checkpoints.save_sync_checkpoint.side_effect = save
    return uow, stored


# --- Likes in ---


@define
class _Import:
    """One run of the import, and what goes wrong at the service meanwhile."""

    # The songs that the user has liked since the run before.
    new: list[_Trouble]
    limit: int | None = None
    force: bool = False
    # The page that the service fails at, or says is the last one.
    fails_at: int | None = None
    cut_at: int | None = None
    # The service says that the user likes nothing.
    says_nothing: bool = False

    @property
    def honest(self) -> bool:
        return self.fails_at is None and self.cut_at is None and not self.says_nothing


_IMPORTS = st.builds(
    _Import,
    new=st.lists(
        st.sampled_from(["none", "none", "first try", "every try", "unreadable"]),
        max_size=6,
    ),
    limit=st.none() | st.integers(1, 4),
    force=st.booleans(),
    fails_at=st.none() | st.integers(0, 3),
    cut_at=st.none() | st.integers(0, 3),
    says_nothing=st.booleans(),
)


@define
class _World:
    """A service with likes, and a library that takes some of them."""

    page_size: int
    now: datetime = _START
    run: _Import = field(factory=lambda: _Import([]))
    # What the user likes there, the latest first.
    songs: list[tuple[str, datetime, _Trouble]] = field(factory=list)
    pages_asked: int = 0
    tries: list[str] = field(factory=list)
    library: dict[str, Track] = field(factory=dict)
    liked: set[UUID] = field(factory=set)
    uow: MagicMock = field(init=False)
    checkpoints: list[SyncCheckpoint] = field(init=False)

    def __attrs_post_init__(self) -> None:
        self.uow, self.checkpoints = _wire(self, "likes")
        likes, records = (
            self.uow.get_like_repository(),
            self.uow.get_connector_repository(),
        )
        records.find_tracks_by_connectors.side_effect = self._find
        likes.get_records.side_effect = self._records
        likes.save_track_likes_batch.side_effect = self._save

    async def _find(self, keys: Sequence[tuple[str, str]], **_: object):
        return {key: self.library[key[1]] for key in keys if key[1] in self.library}

    async def _records(self, ids: Sequence[UUID], service: str, **_: object):
        return {
            one: TrackLike(track_id=one, service=service, user_id=TEST_USER_ID)
            for one in ids
            if one in self.liked
        }

    async def _save(self, rows: Sequence[tuple[UUID, str, datetime]], **_: object):
        self.liked |= {row[0] for row in rows}
        return []

    async def get_likes(self, cursor: str | None = None) -> LikesPage:
        start = int(cursor or 0)
        self.pages_asked += 1
        if self.run.fails_at == start // self.page_size:
            raise ConnectionError("The service is down")
        if self.run.says_nothing:
            return LikesPage(total=0)
        end = start + self.page_size
        page = self.songs[start:end]
        is_last = end >= len(self.songs) or self.run.cut_at == start // self.page_size
        return LikesPage(
            [
                LikedSong(make_connector_track(name), liked_at)
                for name, liked_at, trouble in page
                if trouble != "unreadable"
            ],
            cursor=None if is_last else str(end),
            total=len(self.songs),
            unreadable=sum(trouble == "unreadable" for *_, trouble in page),
        )

    async def ingest_isolating(
        self, _service: str, songs: Sequence[ConnectorTrack], *_: object, **__: object
    ) -> tuple[list[Track], list[ConnectorTrack]]:
        trouble = {name: trouble for name, _, trouble in self.songs}
        taken: list[Track] = []
        refused: list[ConnectorTrack] = []
        for song in songs:
            name = song.connector_track_identifier
            fails = trouble[name] == "every try" or (
                trouble[name] == "first try" and name not in self.tries
            )
            self.tries.append(name)
            if fails:
                refused.append(song)
                continue
            track = make_track(connector_track_identifiers={"spotify": name})
            taken.append(self.library.setdefault(name, track))
        return taken, refused

    def here(self) -> set[str]:
        """The songs that are liked in mixd."""
        return {name for name, track in self.library.items() if track.id in self.liked}

    def import_likes(self, run: _Import) -> OperationResult | None:
        """The next day, the user likes some songs, and then the import runs."""
        self.now += timedelta(days=1)
        self.run = run
        for number, trouble in enumerate(run.new):
            liked_at = self.now - timedelta(hours=12) + timedelta(minutes=number)
            self.songs.insert(0, (f"song-{len(self.songs)}", liked_at, trouble))
        self.pages_asked = 0

        class Clock(datetime):
            @classmethod
            def now(cls, _tz: object = None) -> datetime:
                return self.now

        module = "src.application.use_cases.import_likes"
        command = ImportLikesCommand(
            user_id=TEST_USER_ID,
            connector="spotify",
            max_imports=run.limit,
            force=run.force,
        )
        with (
            patch(f"{module}.datetime", Clock),
            patch(f"{module}.complete_after_import"),
            capture_logs(),
        ):
            use_case = ImportLikesUseCase(resolution=self)
            try:
                return asyncio.run(use_case.execute(command, self.uow))
            except ConnectionError:
                return None


@settings(deadline=None)
@given(runs=st.lists(_IMPORTS, max_size=6), page_size=st.integers(1, 4))
def test_an_import_never_marks_a_song_as_read_that_is_not_here(
    runs: list[_Import], page_size: int
):
    world = _World(page_size)
    for run in [*runs, _Import([]), _Import([])]:
        before = world.here()
        world.import_likes(run)

        arrived = world.here() - before
        waiting = {name for name, _, trouble in world.songs if trouble == "none"}
        waiting -= before
        # It ends after the page that reaches the limit, and nothing else ends it.
        limit = len(world.songs) if run.limit is None else run.limit
        assert len(arrived) < limit + page_size or not arrived
        if run.honest:
            assert len(arrived) >= min(limit, len(waiting))

        mark = (world.checkpoints[-1].cursor or "").partition("|")[0]
        if mark:
            read_until = datetime.fromisoformat(mark)
            assert {name for name, at, _ in world.songs if at < read_until} <= (
                world.here()
            )

    storable = {name for name, _, t in world.songs if t in {"none", "first try"}}
    assert world.here() == storable
    if len(storable) == len(world.songs):
        # Nothing is in doubt, so the next import reads only what is new.
        world.import_likes(_Import(["none"]))
        assert world.pages_asked <= 2


# --- Likes out ---

type _Refusal = Literal["none", "first try", "every try", "no name"]


@define
class _Export:
    """One run of the export, and what goes wrong at the service meanwhile."""

    # The songs that the user has liked in mixd since the run before.
    new: list[_Refusal]
    limit: int | None = None
    down: bool = False
    # The service answers for one song too few.
    miscounts: bool = False


_EXPORTS = st.builds(
    _Export,
    new=st.lists(
        st.sampled_from(["none", "first try", "every try", "no name"]), max_size=4
    ),
    limit=st.none() | st.integers(1, 6),
    down=st.booleans(),
    miscounts=st.booleans(),
)


@define
class _Target:
    """A service that takes likes, and the likes in mixd that are not there yet."""

    run: _Export = field(factory=lambda: _Export([]))
    songs: dict[UUID, tuple[Track, _Refusal]] = field(factory=dict)
    there: set[UUID] = field(factory=set)
    sent: list[UUID] = field(factory=list)
    uow: MagicMock = field(init=False)

    def __attrs_post_init__(self) -> None:
        self.uow, _ = _wire(self, "likes_export")
        likes = self.uow.get_like_repository()
        likes.get_unsynced_likes.side_effect = self._unsent
        likes.save_track_likes_batch.side_effect = self._save
        self.uow.get_track_repository().find_tracks_by_ids.side_effect = self._find
        preferences = self.uow.get_preference_repository()
        preferences.get_preferences.side_effect = self._rated

    async def _unsent(self, *_: object, **__: object) -> dict[UUID, datetime]:
        # A query without an order gives any order.
        return {
            one: datetime.now(UTC)
            for one in reversed(self.songs)
            if one not in self.there
        }

    async def _rated(
        self, ids: Sequence[UUID], **_: object
    ) -> dict[UUID, TrackPreference]:
        return {
            one: TrackPreference(TEST_USER_ID, one, "yah", "manual", datetime.now(UTC))
            for one in ids
        }

    async def _find(self, ids: Sequence[UUID], **_: object) -> dict[UUID, Track]:
        return {one: self.songs[one][0] for one in reversed(ids)}

    async def _save(self, rows: Sequence[tuple[UUID, str, datetime]], **_: object):
        self.there |= {row[0] for row in rows}
        return []

    async def remove_likes(self, likes: Sequence[object]) -> list[object]:
        raise AssertionError("No song was turned down")

    async def add_likes(self, songs: Sequence[Track]) -> list[LikeResult]:
        assert not {song.id for song in songs} & self.there
        if self.run.down:
            raise ConnectionError("The service is down")
        refusals = [self.songs[song.id][1] for song in songs]
        results = list(map(self._answer, songs, refusals, strict=True))
        return results[1:] if self.run.miscounts else results

    def _answer(self, song: Track, refusal: _Refusal) -> LikeResult:
        if refusal == "no name":
            return LikeResult("unsendable")
        fails = refusal == "every try" or (
            refusal == "first try" and song.id not in self.sent
        )
        self.sent.append(song.id)
        return LikeResult("failed", "refused") if fails else LikeResult("liked")

    def export_likes(self, run: _Export) -> OperationResult:
        self.run = run
        for refusal in run.new:
            song = make_track(connector_track_identifiers={})
            self.songs[song.id] = (song, refusal)
        command = ExportLikesCommand(
            user_id=TEST_USER_ID, connector="spotify", max_exports=run.limit
        )
        with capture_logs():
            return asyncio.run(ExportLikesUseCase().execute(command, self.uow))


@settings(deadline=None)
@given(runs=st.lists(_EXPORTS, max_size=3), limit=st.integers(1, 3))
def test_an_export_gives_every_song_its_turn(runs: list[_Export], limit: int):
    target = _Target()
    for run in runs:
        before = set(target.there)
        result = target.export_likes(run)

        arrived = target.there - before
        assert run.limit is None or len(arrived) <= run.limit
        assert result.summary_metrics.get("exported") == len(arrived)
        if run.down:
            # Ten failures in a row end the run. A batch is never larger than this.
            assert result.summary_metrics.get("errors") < 10 + (run.limit or 50)

    # The likes that can arrive do, however many are there that never will. The order
    # is random, so this has an end that no run of bad luck reaches.
    can_arrive = {
        one for one, (_, why) in target.songs.items() if why in {"none", "first try"}
    }
    for _ in range(500):
        if target.there == can_arrive:
            break
        target.export_likes(_Export([], limit=limit))
    assert target.there == can_arrive
