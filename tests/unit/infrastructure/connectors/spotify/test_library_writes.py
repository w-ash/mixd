"""Likes on Spotify: what mixd asks the library for.

The contract suite has what every service that takes likes does.
"""

from datetime import UTC, datetime

from tests.fixtures import make_track
from tests.fixtures.service_likes import SERVICE_LIKES, RemoteLikes

_LONG_AGO = datetime(2019, 5, 1, 12, tzinfo=UTC)


def _songs(*titles: str):
    return [
        make_track(title=title, connector_track_identifiers={"spotify": title})
        for title in titles
    ]


async def test_a_song_that_is_saved_already_keeps_its_date():
    """Saved again, an old like could become the latest one of the user's list."""
    remote = RemoteLikes({"Old": _LONG_AGO})

    results = await SERVICE_LIKES["spotify"](remote).add_likes(_songs("Old", "New"))

    assert [r.outcome for r in results] == ["done", "done"]
    assert remote.writes == ["New"]
    assert remote.liked["Old"] == _LONG_AGO


async def test_a_song_that_spotify_says_nothing_about_is_not_saved():
    remote = RemoteLikes(down=True)

    [result] = await SERVICE_LIKES["spotify"](remote).add_likes(_songs("Airbag"))

    assert (result.outcome, result.may_be_there) == ("failed", False)
    assert remote.writes == []


async def test_one_wrong_song_costs_only_itself():
    """Spotify takes 40 songs a request, and refuses them all for one."""
    titles = [f"Song {n}" for n in range(100)]
    remote = RemoteLikes(refuses=frozenset({"Song 57"}))

    results = await SERVICE_LIKES["spotify"](remote).add_likes(_songs(*titles))

    outcomes = {t: r.outcome for t, r in zip(titles, results, strict=True)}
    assert outcomes == dict.fromkeys(titles, "done") | {"Song 57": "unsendable"}
    assert remote.liked.keys() == set(titles) - {"Song 57"}


async def test_a_refusal_of_every_song_is_no_fault_of_the_songs():
    """Spotify can withdraw the address. The export has to see that and give up."""
    titles = [f"Song {n}" for n in range(40)]
    remote = RemoteLikes(refuses=frozenset(titles))

    results = await SERVICE_LIKES["spotify"](remote).add_likes(_songs(*titles))

    assert {r.outcome for r in results} == {"failed"}
