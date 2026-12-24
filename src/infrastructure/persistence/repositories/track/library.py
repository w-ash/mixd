"""The library rule: which of a user's tracks are in their library.

A track is in the library when the user has a counted play, a like, a playlist
entry, a preference or a tag on it. Without any of them, the user has only ever
skipped it. Nothing is stored: each read states the rule as a condition.

A read that shows the user their library applies the rule. A read that resolves,
imports, projects, places or merges tracks must not: a track outside the library
keeps its identity, and the next play brings it back.
"""

from sqlalchemy import ColumnElement, exists, not_, or_

from src.domain.repositories.track import LibraryScope
from src.infrastructure.persistence.database.models import (
    DBPlaylist,
    DBPlaylistTrack,
    DBTrack,
    DBTrackLike,
    DBTrackPreference,
    DBTrackTag,
)


def in_library(user_id: str) -> ColumnElement[bool]:
    """Whether the ``tracks`` row of the statement is in the user's library."""
    marks = [
        exists().where(mark.track_id == DBTrack.id, mark.user_id == user_id)
        for mark in (DBTrackLike, DBTrackPreference, DBTrackTag)
    ]
    # ``playlist_tracks`` has no user and no policy: the playlist names the owner.
    playlist_entry = exists().where(
        DBPlaylistTrack.track_id == DBTrack.id,
        DBPlaylist.id == DBPlaylistTrack.playlist_id,
        DBPlaylist.user_id == user_id,
    )
    return or_(
        DBTrack.play_count > 0,
        # Named, because a statement can also read one of the marks itself.
        *(evidence.correlate(DBTrack) for evidence in (*marks, playlist_entry)),
    )


def library_conditions(
    scope: LibraryScope, *, user_id: str
) -> list[ColumnElement[bool]]:
    """The conditions that keep the tracks of ``scope``."""
    match scope:
        case "in":
            return [in_library(user_id)]
        case "skipped":
            return [not_(in_library(user_id))]
        case "all":
            return []
