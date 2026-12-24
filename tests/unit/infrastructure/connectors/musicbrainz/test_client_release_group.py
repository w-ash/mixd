"""Release groups on the MusicBrainz client, against trimmed live responses.

Also what each of its identity calls makes of a fault.

``fixtures/`` holds real answers from 2026-12-22, cut to a few entries.
"""

from collections.abc import Awaitable, Callable
import json
from pathlib import Path

import httpx2
import pytest
from tenacity import AsyncRetrying, stop_after_attempt

from src.domain.exceptions import ServiceUnavailableError
from src.infrastructure.connectors._shared import rate_limiting
from src.infrastructure.connectors.musicbrainz.album_enrichment import (
    MusicBrainzAlbumEnrichmentProvider,
)
from src.infrastructure.connectors.musicbrainz.client import MusicBrainzAPIClient
from src.infrastructure.connectors.musicbrainz.conversions import convert_release_group
from tests.fixtures.connector_transport import recording_client

FIXTURES = Path(__file__).parent / "fixtures"
NEVERMIND_MBID = "1b022e01-4da6-387b-8658-8678046e4cef"


def _live(name: str) -> dict[str, object]:
    return json.loads((FIXTURES / f"{name}.json").read_text())


type Handler = Callable[[httpx2.Request], httpx2.Response]
type Serve = Callable[
    [dict[str, object] | Handler], tuple[MusicBrainzAPIClient, list[httpx2.Request]]
]


@pytest.fixture
def serve(monkeypatch: pytest.MonkeyPatch) -> Serve:
    """Build a client that a handler, or one JSON body, answers."""
    # A fresh limiter keeps the 1 req/s bucket full for the test's one call.
    monkeypatch.setattr(rate_limiting, "_LIMITERS", {})

    def _serve(
        answer: dict[str, object] | Handler,
    ) -> tuple[MusicBrainzAPIClient, list[httpx2.Request]]:
        client = MusicBrainzAPIClient()
        client._client, requests = recording_client(
            answer if callable(answer) else lambda _: httpx2.Response(200, json=answer),
            "https://musicbrainz.org/ws/2",
        )
        return client, requests

    return _serve


class TestRecordingByIsrc:
    async def test_the_lookup_asks_for_nothing_the_resource_refuses(self, serve: Serve):
        """``inc=release-groups`` is a 400 here, which reads as a catalog miss."""

        def answer(request: httpx2.Request) -> httpx2.Response:
            if "release-groups" in request.url.params["inc"].split("+"):
                return httpx2.Response(400, json=_live("isrc_400_release_groups_inc"))
            return httpx2.Response(
                200, json={"recordings": [{"id": "rec-1", "title": "Lithium"}]}
            )

        client, _ = serve(answer)

        found = await client.get_recording_by_isrc("USGF19942501")

        assert found is not None
        assert found.id == "rec-1"


class TestSearchReleaseGroup:
    async def test_hits_carry_what_agreement_reads(self, serve: Serve):
        client, requests = serve(_live("release_group_search"))

        hits = [
            convert_release_group(hit)
            for hit in await client.search_release_group("Nevermind", "Nirvana")
        ]

        (request,) = requests
        assert request.url.path == "/ws/2/release-group"
        assert (
            request.url.params["query"]
            == 'releasegroup:"Nevermind" AND artist:"Nirvana"'
        )
        assert [
            (
                hit.title,
                hit.primary_credit,
                hit.album_type,
                hit.secondary_types,
                hit.first_release_date and hit.first_release_date.date().isoformat(),
            )
            for hit in hits
        ] == [
            ("Nevermind", "Nirvana", "album", frozenset(), "1991-09-24"),
            (
                "Nevermind Sessions",
                "Nirvana",
                "album",
                frozenset({"compilation"}),
                None,
            ),
            (
                "Nevermind, It\u2019s an Interview",
                "Nirvana",
                "other",
                frozenset({"interview"}),
                "1992-01-01",
            ),
            ("Nevermind Demos & Outtakes", "Nirvana", "other", frozenset(), None),
        ]

    async def test_a_quoted_title_cannot_break_out_of_the_lucene_phrase(
        self, serve: Serve
    ):
        client, requests = serve({"release-groups": []})

        _ = await client.search_release_group('The "Swim"', "Caribou")

        assert (
            requests[0].url.params["query"]
            == 'releasegroup:"The \\"Swim\\"" AND artist:"Caribou"'
        )

    @pytest.mark.parametrize(("title", "artist"), [("", "Caribou"), ("Swim", "")])
    async def test_half_a_question_never_reaches_the_api(
        self, serve: Serve, title: str, artist: str
    ):
        client, requests = serve({"release-groups": [{"id": "rg-1"}]})

        assert await client.search_release_group(title, artist) == []
        assert requests == []

    async def test_a_body_without_groups_is_no_hits(self, serve: Serve):
        client, _ = serve({})

        assert await client.search_release_group("Swim", "Caribou") == []


class TestGetReleaseGroup:
    async def test_the_lookup_states_credits_editions_and_links(self, serve: Serve):
        client, requests = serve(_live("release_group_lookup"))

        group = await client.get_release_group(NEVERMIND_MBID)

        (request,) = requests
        assert request.url.path == f"/ws/2/release-group/{NEVERMIND_MBID}"
        assert set(request.url.params["inc"].split("+")) == {
            "artist-credits",
            "releases",
            "url-rels",
        }
        assert group is not None
        assert convert_release_group(group).primary_credit == "Nirvana"
        # Editions of one album pad the same barcode differently, or have none.
        assert [release.barcode for release in group.releases] == [
            "720642442524",
            "0720642442524",
            "",
        ]
        assert "https://www.discogs.com/master/13814" in [
            relation.url.resource for relation in group.relations if relation.url
        ]

    async def test_a_release_states_the_group_it_is_an_edition_of(self, serve: Serve):
        client, requests = serve(_live("release_lookup"))
        provider = MusicBrainzAlbumEnrichmentProvider(client)

        release = await provider.lookup_release("eccae410-7577-4daa-b602-92d305828331")

        (request,) = requests
        assert request.url.path == "/ws/2/release/eccae410-7577-4daa-b602-92d305828331"
        assert set(request.url.params["inc"].split("+")) == {
            "artist-credits",
            "release-groups",
        }
        assert release is not None
        assert release.barcode == "720642442524"
        assert release.group.mbid == NEVERMIND_MBID
        assert release.group.primary_credit == "Nirvana"
        assert release.group.edition_titles == ("Nevermind",)

    async def test_a_body_without_an_id_is_no_release_group(self, serve: Serve):
        client, _ = serve({"error": "Not Found"})

        assert await client.get_release_group(NEVERMIND_MBID) is None

    async def test_an_empty_mbid_never_reaches_the_api(self, serve: Serve):
        client, requests = serve({"id": NEVERMIND_MBID})

        assert await client.get_release_group("") is None
        assert requests == []


type Ask = Callable[[MusicBrainzAPIClient], Awaitable[object]]


@pytest.mark.parametrize(
    ("ask", "nothing"),
    [
        (lambda client: client.search_release_group("Swim", "Caribou"), []),
        (lambda client: client.get_release_group(NEVERMIND_MBID), None),
        (lambda client: client.get_release(NEVERMIND_MBID), None),
        (lambda client: client.search_artist("Caribou"), []),
        (lambda client: client.get_artist(NEVERMIND_MBID), None),
    ],
    ids=["search", "release-group", "release", "artist-search", "artist"],
)
class TestFaults:
    """No match, an outage, and a refused question are three different answers."""

    @pytest.fixture
    def failing(
        self, serve: Serve
    ) -> Callable[[int | Exception], MusicBrainzAPIClient]:
        def _failing(fault: int | Exception) -> MusicBrainzAPIClient:
            def answer(request: httpx2.Request) -> httpx2.Response:
                if isinstance(fault, Exception):
                    raise fault
                return httpx2.Response(fault, request=request)

            client, _ = serve(answer)
            # The retry waits are the policy's own tests' business.
            client._retry_policy = AsyncRetrying(
                stop=stop_after_attempt(1), reraise=True
            )
            return client

        return _failing

    async def test_not_found_is_an_answer(self, failing, ask: Ask, nothing: object):
        assert await ask(failing(404)) == nothing

    @pytest.mark.parametrize(
        "fault", [503, 502, 429, 403, httpx2.ConnectError("name not found")]
    )
    async def test_an_outage_is_raised(
        self, failing, ask: Ask, nothing: object, fault: int | Exception
    ):
        with pytest.raises(ServiceUnavailableError, match="MusicBrainz did not answer"):
            _ = await ask(failing(fault))

    async def test_a_refused_question_is_no_outage(
        self, failing, ask: Ask, nothing: object
    ):
        with pytest.raises(httpx2.HTTPStatusError):
            _ = await ask(failing(400))


async def test_only_a_lookup_states_the_groups_pages(serve: Serve):
    """An answer that was not asked for them must not read as "it has none"."""
    searched, _ = serve(_live("release_group_search"))
    released, _ = serve(_live("release_lookup"))
    looked_up, _ = serve({"id": "rg-1", "title": "Swim", "relations": []})

    hits = await MusicBrainzAlbumEnrichmentProvider(searched).search_release_groups(
        "Nevermind", "Nirvana"
    )
    release = await MusicBrainzAlbumEnrichmentProvider(released).lookup_release("rel")
    group = await MusicBrainzAlbumEnrichmentProvider(looked_up).lookup_release_group(
        "rg-1"
    )

    assert {hit.urls for hit in hits} == {None}
    assert release is not None
    assert release.group.urls is None
    assert group is not None
    assert group.urls == ()
