"""What a write did to a playlist, for a result, a log line and a run's history."""

from collections.abc import Mapping, Sequence
from typing import Final, Self, cast
from uuid import UUID

from attrs import define

from src.application.use_cases._shared.service_links import PlaylistPlace
from src.domain.entities.shared import JsonValue
from src.domain.entities.track import Track
from src.domain.entities.workflow import WorkflowRun
from src.domain.playlist.edits import PlaylistEdit, PlaylistEditType

# The most songs of one list that a run's history names. The total stands beside it.
_MOST_NAMED: Final = 100


@define(frozen=True, slots=True)
class PlaylistChanges:
    """The songs that a write added and removed, and those that didn't get there."""

    added: Sequence[Track] = ()
    removed: Sequence[Track] = ()
    moved: int = 0
    # The service doesn't have them, as far as mixd knows.
    missing: Sequence[Track] = ()
    # The search for them got no answer. The next run asks again.
    unanswered: Sequence[Track] = ()

    @classmethod
    def from_edits(
        cls, edits: Sequence[PlaylistEdit], songs: Mapping[UUID, Track]
    ) -> Self:
        """The changes that a list of edits makes. ``songs`` holds every song in it."""

        def _songs(kind: PlaylistEditType) -> list[Track]:
            return [songs[edit.slot.song] for edit in edits if edit.type is kind]

        return cls(
            added=_songs(PlaylistEditType.ADD),
            removed=_songs(PlaylistEditType.REMOVE),
            moved=len(_songs(PlaylistEditType.MOVE)),
        )

    @property
    def total(self) -> int:
        """How many edits were made."""
        return len(self.added) + len(self.removed) + self.moved

    def to_node_details(
        self,
        playlist_id: str,
        connector: str | None = None,
        place: PlaylistPlace | None = None,
    ) -> dict[str, JsonValue]:
        """The changes as a run's history stores them, in plain JSON types."""
        details: dict[str, JsonValue] = {
            "tracks_moved": self.moved,
            "playlist_id": playlist_id,
            "connector": connector,
            "open_url": place and place.open_url,
            "open_hint": place and place.open_hint,
        }
        for name, songs in (
            ("tracks_added", self.added),
            ("tracks_removed", self.removed),
            ("tracks_missing", self.missing),
            ("tracks_unanswered", self.unanswered),
        ):
            details[name] = [_summary(song) for song in songs[:_MOST_NAMED]]
            details[f"{name}_total"] = len(songs)
        return details


def _summary(song: Track) -> JsonValue:
    return {
        "track_id": str(song.id),
        "title": song.title or "Unknown",
        "artists": song.artists_display or "Unknown",
    }


@define(frozen=True, slots=True)
class SongsLeftOut:
    """The songs that one step of a run didn't get to a service, for a person to read."""

    service: str
    # Each as "title by artist", at most ``_MOST_NAMED``. The totals count them all.
    missing: Sequence[str]
    missing_total: int
    unanswered: Sequence[str]
    unanswered_total: int


def songs_left_out(run: WorkflowRun) -> list[SongsLeftOut]:
    """Read back what ``to_node_details`` stored, for each step that left songs out."""
    stored = [
        cast("Mapping[str, JsonValue]", node.node_details["playlist_changes"])
        for node in run.nodes
        if node.node_details and "playlist_changes" in node.node_details
    ]
    steps = [
        SongsLeftOut(
            str(changes.get("connector")),
            _names(changes, "tracks_missing"),
            cast("int", changes.get("tracks_missing_total", 0)),
            _names(changes, "tracks_unanswered"),
            cast("int", changes.get("tracks_unanswered_total", 0)),
        )
        for changes in stored
    ]
    return [step for step in steps if step.missing or step.unanswered]


def _names(changes: Mapping[str, JsonValue], key: str) -> list[str]:
    songs = cast("Sequence[Mapping[str, JsonValue]]", changes.get(key, []))
    return [f"{song['title']} by {song['artists']}" for song in songs]
