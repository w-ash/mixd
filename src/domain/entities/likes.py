"""Likes as they travel between mixd and a service, in either direction."""

from datetime import datetime
from typing import Literal

from attrs import define, field

from .track import ConnectorTrack, Track


@define(frozen=True, slots=True)
class LikedSong:
    """One song that the user likes on a service."""

    song: ConnectorTrack
    # None: the service doesn't say.
    liked_at: datetime | None = None


@define(frozen=True, slots=True)
class LikesPage:
    """A part of the songs that the user likes on a service."""

    songs: tuple[LikedSong, ...] = field(default=(), converter=tuple)
    # What asks for the next page. None: this page is the last one.
    cursor: str | None = None
    # How many songs the user likes there in all, if the service says so.
    total: int | None = None
    # How many songs of the page mixd can't read.
    unreadable: int = 0
    # How many entries of the page have no song at all.
    empty: int = 0


type LikeOutcome = Literal["liked", "failed", "unsendable"]
"""What became of one like that mixd sent to a service.

``failed`` — it can work the next time.
``unsendable`` — mixd knows too little of the song to name it to that service, the
user dislikes the song there, or the service refuses it for good.
"""


@define(frozen=True, slots=True)
class LikeResult:
    """The outcome for one song."""

    outcome: LikeOutcome
    # What went wrong, for a like that failed.
    error: str = ""
    # It failed with one request that was about several songs.
    shares_request: bool = False
    # It failed without an answer, so the like can be there all the same.
    may_be_there: bool = False


@define(frozen=True, slots=True)
class LikeToRemove:
    """A song whose like mixd takes back at a service."""

    song: Track
    # Every id that the service has for the song. A like on one that is left out
    # would come back with the next import.
    service_ids: tuple[str, ...] = ()


type RemovalOutcome = Literal["removed", "failed", "unsendable"]
"""What became of one like that mixd took back.

``removed`` — the user doesn't like the song there now, also if they didn't before.
``failed`` — it can work the next time.
``unsendable`` — mixd can't name the song to that service.
"""


@define(frozen=True, slots=True)
class RemovalResult:
    """The outcome for one song."""

    outcome: RemovalOutcome
    # What went wrong, for a removal that failed.
    error: str = ""
    # It failed with one request that was about several songs.
    shares_request: bool = False
