"""The library rule: which of a user's tracks are in their library.

A track is in the library when the user has a counted play, a like, a playlist
entry, a preference or a tag on it. Nothing is stored: each read states the rule
as a condition.

A read that shows the user their library applies the rule. A read that resolves,
imports, projects, places or merges tracks must not: a track outside the library
keeps its identity, and the next play brings it back.
"""

from sqlalchemy import ColumnElement, not_, or_, select, union_all

from src.domain.repositories.track import LibraryScope
from src.infrastructure.persistence.database.models import (
    DBPlaylist,
    DBPlaylistTrack,
    DBTrack,
    DBTrackLike,
    DBTrackPreference,
    DBTrackTag,
)


def in_library(user_id: str, *, few: bool = False) -> ColumnElement[bool]:
    """Whether the ``tracks`` row of the statement is in the user's library.

    The marks are one list that the database reads once for a statement. As one
    ``EXISTS`` for each track, they take it several times longer to total an
    artist list. The list has to fit in ``work_mem`` times
    ``hash_mem_multiplier``, or it is read again for each track: about 200,000
    marks at 4 MB and 2. Raise those settings before a user gets there.

    ``few`` is for a statement that reads only the tracks of some artists or
    albums. It looks up the marks of each track, which takes less than the list.
    """
    marks = [
        select(mark.track_id).where(mark.user_id == user_id)
        for mark in (DBTrackPreference, DBTrackTag)
    ]
    marks.append(
        select(DBTrackLike.track_id).where(
            DBTrackLike.user_id == user_id, DBTrackLike.taken_back_at.is_(None)
        )
    )
    # ``playlist_tracks`` has no user and no policy: the playlist names the owner.
    # An entry that matches no track has a NULL, which would make NOT IN unknown.
    playlist_entries = (
        select(DBPlaylistTrack.track_id)
        .join(DBPlaylist, DBPlaylist.id == DBPlaylistTrack.playlist_id)
        .where(DBPlaylist.user_id == user_id, DBPlaylistTrack.track_id.is_not(None))
    )
    if few:
        return or_(
            DBTrack.play_count > 0,
            *(
                marked
                .where(marked.selected_columns.track_id == DBTrack.id)
                .correlate(DBTrack)
                .exists()
                for marked in (*marks, playlist_entries)
            ),
        )
    return or_(
        DBTrack.play_count > 0,
        DBTrack.id.in_(union_all(*marks, playlist_entries)),
    )


def library_conditions(
    scope: LibraryScope, *, user_id: str
) -> list[ColumnElement[bool]]:
    """The conditions that keep the tracks of ``scope``."""
    match scope:
        case "in":
            return [in_library(user_id)]
        case "out":
            return [not_(in_library(user_id))]
        case "all":
            return []
