"""The evidence of a playlist write in a run's history."""

import json

from src.application.use_cases._shared.playlist_results import PlaylistChanges
from src.application.use_cases._shared.service_links import PlaylistPlace
from src.domain.playlist.edits import PlaylistSlot, plan_playlist_edits
from tests.fixtures import make_track, make_tracks


def test_the_history_names_the_songs_in_plain_json() -> None:
    """``node_details`` is a JSONB column, whose adapter knows no ``UUID``."""
    stays, goes, comes, missing, unanswered = (
        make_track(title=title, artist="Radiohead")
        for title in ("Airbag", "Creep", "Lucky", "Lull", "Lift")
    )
    songs = {song.id: song for song in (stays, goes, comes)}
    slot = {song.id: PlaylistSlot(song.id, song.title) for song in songs.values()}
    edits = plan_playlist_edits(
        [slot[goes.id], slot[stays.id]], [slot[stays.id], slot[comes.id]]
    )
    made = PlaylistChanges.from_edits(edits, songs)
    changes = PlaylistChanges(
        made.added, made.removed, made.moved, [missing], [unanswered]
    )

    details = json.loads(
        json.dumps(
            changes.to_node_details("p1", "spotify", PlaylistPlace("https://open/p1"))
        )
    )

    def named(song) -> dict[str, str]:
        return {"track_id": str(song.id), "title": song.title, "artists": "Radiohead"}

    assert details == {
        "playlist_id": "p1",
        "connector": "spotify",
        "open_url": "https://open/p1",
        "open_hint": None,
        "tracks_added": [named(comes)],
        "tracks_added_total": 1,
        "tracks_removed": [named(goes)],
        "tracks_removed_total": 1,
        "tracks_moved": 0,
        "tracks_missing": [named(missing)],
        "tracks_missing_total": 1,
        "tracks_unanswered": [named(unanswered)],
        "tracks_unanswered_total": 1,
    }


def test_a_long_list_is_cut_and_keeps_its_total() -> None:
    """The history is a JSON column, and a playlist can hold 10,000 songs."""
    details = PlaylistChanges(added=make_tracks(count=101)).to_node_details("p1")

    assert len(details["tracks_added"]) == 100
    assert details["tracks_added_total"] == 101
