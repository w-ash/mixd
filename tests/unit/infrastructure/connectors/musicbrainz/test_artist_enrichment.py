"""MusicBrainz as the source of artist identity: the questions, and the answers.

``fixtures/`` holds real answers from December 2026.
"""

from typing import Any

import httpx2
import pytest
from tenacity import AsyncRetrying, stop_after_attempt

from src.domain.matching.artist_enrichment import ArtistAliasRecord, ArtistPage
from src.infrastructure.connectors.musicbrainz.artist_enrichment import (
    MusicBrainzArtistEnrichmentProvider,
    artist_kind_of,
    to_artist_lookup,
)
from src.infrastructure.connectors.musicbrainz.models import MusicBrainzArtist

from .conftest import Serve, live

CARIBOU, RADIOHEAD = "4aEnNH9PuU1HF3TsZTru54", "4Z8W4fKeB5YxbusRsdQVPb"
CARIBOU_MBID = "735e3514-a8ae-401f-af3b-6300df1b8d2c"

STRFKR: dict[str, Any] = {
    "id": "d368baa8-21ca-4759-9731-0b2753071ad8",
    "name": "Starfucker",
    "type": "Group",
    "disambiguation": "US indie band",
    "aliases": [
        {"name": "STRFKR", "sort-name": "STRFKR", "primary": True, "locale": "en"},
        {"name": "Pyramiddd", "sort-name": "Pyramiddd", "type": "Artist name"},
        {"name": ""},
    ],
}


class TestArtistKind:
    @pytest.mark.parametrize(
        ("mb_type", "expected"),
        [
            ("Person", "person"),
            ("Group", "group"),
            ("Orchestra", "group"),
            ("Choir", "group"),
            ("Character", "other"),
            ("Other", "other"),
            (None, None),
            ("", None),
        ],
    )
    def test_musicbrainz_types_map_to_the_domain_vocabulary(
        self, mb_type: str | None, expected: str | None
    ):
        assert artist_kind_of(mb_type) == expected


def test_an_artist_carries_its_kind_and_each_named_alias():
    lookup = to_artist_lookup(MusicBrainzArtist.model_validate(STRFKR))

    assert (lookup.kind, lookup.disambiguation) == ("group", "US indie band")
    assert lookup.aliases == (
        ArtistAliasRecord("STRFKR", "STRFKR", None, "en"),
        ArtistAliasRecord("Pyramiddd", "Pyramiddd", "Artist name"),
    )
    assert lookup.alias_names() == ("Starfucker", "STRFKR", "Pyramiddd")


def _link(mbid: str, *, ended: bool = False) -> dict[str, Any]:
    return {"ended": ended, "artist": {"id": mbid, "name": "Freestyle"}}


def _spotify(*identifiers: str) -> list[ArtistPage]:
    return [("spotify", identifier) for identifier in identifiers]


class TestByPage:
    async def test_each_page_leads_to_the_artists_linked_to_it(self, serve: Serve):
        client, requests = serve(live("spotify_artist_pages"))
        unknown = "0000000000000000000000"

        answers = await MusicBrainzArtistEnrichmentProvider(client).find_by_page(
            _spotify(RADIOHEAD, CARIBOU, unknown)
        )

        (request,) = requests
        assert request.url.path == "/ws/2/url"
        assert request.url.params["inc"] == "artist-rels"
        assert request.url.params.get_list("resource") == [
            f"https://open.spotify.com/artist/{i}"
            for i in (RADIOHEAD, CARIBOU, unknown)
        ]
        assert answers.found == {
            ("spotify", CARIBOU): [CARIBOU_MBID],
            ("spotify", RADIOHEAD): ["a74b1b7f-71a5-4011-9441-d0b5e4122711"],
        }
        assert (answers.unanswered, answers.unusable) == (frozenset(), frozenset())

    async def test_one_known_page_comes_without_a_list(self, serve: Serve):
        client, _ = serve(live("spotify_artist_page"))

        answers = await MusicBrainzArtistEnrichmentProvider(client).find_by_page(
            _spotify(CARIBOU)
        )

        assert answers.found == {("spotify", CARIBOU): [CARIBOU_MBID]}

    async def test_a_link_that_ended_leads_nowhere(self, serve: Serve):
        """The page can show another act since then."""
        client, _ = serve({
            "resource": "https://open.spotify.com/artist/sp-1",
            "relations": [_link("mb-old", ended=True), _link("mb-now")],
        })

        answers = await MusicBrainzArtistEnrichmentProvider(client).find_by_page(
            _spotify("sp-1")
        )

        assert answers.found == {("spotify", "sp-1"): ["mb-now"]}

    async def test_no_known_page_is_a_404_and_an_answer(self, serve: Serve):
        client, _ = serve(lambda _: httpx2.Response(404, json={"error": "Not Found"}))

        answers = await MusicBrainzArtistEnrichmentProvider(client).find_by_page(
            _spotify("sp-1")
        )

        assert (answers.found, answers.unanswered) == ({}, frozenset())

    async def test_an_apple_page_is_found_in_any_country(self, serve: Serve):
        at = "https://music.apple.com/{}/artist/{}".format
        linked = {
            at("gb", "657515"): [_link("mb-radiohead")],
            # Two countries of one page: one link is over.
            at("us", "42"): [_link("mb-old", ended=True)],
            at("jp", "42"): [_link("mb-caribou")],
        }

        def answer(request: httpx2.Request) -> httpx2.Response:
            if "query" in request.url.params:
                # The search says nothing about links that ended, and "*" can be more
                # than a country.
                strays = [at("gb/album", "657515"), at("us", "6575150")]
                hits = [{"resource": url} for url in (*linked, *strays)]
                return httpx2.Response(200, json={"count": len(hits), "urls": hits})
            pages = [
                {"resource": url, "relations": linked[url]}
                for url in request.url.params.get_list("resource")
            ]
            return httpx2.Response(200, json={"urls": pages})

        client, requests = serve(answer)

        answers = await MusicBrainzArtistEnrichmentProvider(client).find_by_page([
            ("apple", "657515"),
            ("apple", "42"),
            ("apple", "7"),
        ])

        assert requests[0].url.path == requests[1].url.path == "/ws/2/url"
        assert requests[0].url.params["query"] == " OR ".join(
            rf"url:https\:\/\/music.apple.com\/*\/artist\/{i}"
            for i in ("657515", 42, 7)
        )
        assert answers.found == {
            ("apple", "657515"): ["mb-radiohead"],
            ("apple", "42"): ["mb-caribou"],
        }
        assert (answers.unanswered, answers.unusable) == (frozenset(), frozenset())

    async def test_each_service_is_asked_about_under_its_own_address(
        self, serve: Serve
    ):
        """TIDAL's is not the page that mixd opens. Last.fm's names no artist."""
        address = "https://tidal.com/artist/3498232"
        client, requests = serve({"resource": address, "relations": [_link("mb-1")]})

        answers = await MusicBrainzArtistEnrichmentProvider(client).find_by_page([
            ("tidal", "3498232"),
            ("lastfm", "Caribou"),
        ])

        assert requests[0].url.params.get_list("resource") == [address]
        assert answers.found == {("tidal", "3498232"): ["mb-1"]}
        assert answers.unusable == {("lastfm", "Caribou")}

    async def test_an_outage_leaves_every_page_open(self, serve: Serve):
        client, _ = serve(lambda _: httpx2.Response(503))
        client._retry_policy = AsyncRetrying(stop=stop_after_attempt(1), reraise=True)
        pages = [("spotify", "sp-1"), ("apple", "1"), ("lastfm", "Caribou")]

        answers = await MusicBrainzArtistEnrichmentProvider(client).find_by_page(pages)

        assert answers.found == {}
        assert answers.unanswered == set(pages[:2])


class TestSearch:
    async def test_a_name_is_searched_as_an_alias_too(self, serve: Serve):
        """ "STRFKR" is only an alias: a search of names alone finds nothing."""
        client, requests = serve({"artists": [STRFKR]})

        answers = await MusicBrainzArtistEnrichmentProvider(client).search_artists([
            "STRFKR",
            'The "Band"',
        ])

        (request,) = requests
        assert request.url.path == "/ws/2/artist"
        assert request.url.params["query"] == (
            'artist:"STRFKR" OR alias:"STRFKR"'
            ' OR artist:"The \\"Band\\"" OR alias:"The \\"Band\\""'
        )
        (hit,) = answers.found["STRFKR"]
        assert hit.name == "Starfucker"

    async def test_artists_are_read_by_id(self, serve: Serve):
        """The lost ones are asked for again, together: each can be a merged one."""

        def answer(request: httpx2.Request) -> httpx2.Response:
            known = STRFKR["id"] in request.url.params["query"]
            return httpx2.Response(200, json={"artists": [STRFKR] if known else []})

        client, requests = serve(answer)

        answers = await MusicBrainzArtistEnrichmentProvider(client).get_artists([
            STRFKR["id"],
            "mb-gone",
            "mb-lost",
        ])

        assert [request.url.params["query"] for request in requests] == [
            f"arid:({STRFKR['id']} OR mb-gone OR mb-lost)",
            "arid:(mb-gone OR mb-lost)",
        ]
        assert list(answers.found) == [STRFKR["id"]]

    async def test_a_merged_artist_stands_under_the_id_that_was_asked_for(
        self, serve: Serve
    ):
        """One answer has the newer ids of two. Each lost id is then asked alone."""
        newer = {"mb-a": "mb-1", "mb-b": "mb-2"}

        def answer(request: httpx2.Request) -> httpx2.Response:
            query = request.url.params["query"]
            hits = {new for old, new in newer.items() if old in query}
            hits |= {i for i in ("mb-1", "mb-c") if i in query}
            return httpx2.Response(
                200, json={"artists": [{"id": hit, "name": hit} for hit in hits]}
            )

        client, _ = serve(answer)
        provider = MusicBrainzArtistEnrichmentProvider(client)

        one = await provider.get_artists(["mb-a", "mb-c"])
        two = await provider.get_artists(["mb-a", "mb-b", "mb-c", "mb-gone"])
        # The artist's own id is the old one, and its page leads to the newer one.
        both = await provider.get_artists(["mb-a", "mb-1"])

        assert {i: a.mbid for i, a in one.found.items()} == {
            "mb-a": "mb-1",
            "mb-c": "mb-c",
        }
        assert {i: a.mbid for i, a in two.found.items()} == {
            "mb-a": "mb-1",
            "mb-b": "mb-2",
            "mb-c": "mb-c",
        }
        assert {i: a.mbid for i, a in both.found.items()} == {
            "mb-a": "mb-1",
            "mb-1": "mb-1",
        }
