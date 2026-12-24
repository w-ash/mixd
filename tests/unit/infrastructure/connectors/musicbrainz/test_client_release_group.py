"""Release groups on the MusicBrainz client, against trimmed live responses.

Also what each of its identity calls makes of a fault.

``fixtures/`` holds real answers from December 2026, cut to a few entries.
"""

from collections.abc import Awaitable, Callable
import json
from pathlib import Path

import httpx2
import pytest
from tenacity import AsyncRetrying, stop_after_attempt

from src.domain.exceptions import ServiceUnavailableError
from src.domain.matching.album_enrichment import AlbumQuery
from src.infrastructure.connectors._shared import rate_limiting
from src.infrastructure.connectors.musicbrainz.album_enrichment import (
    MusicBrainzAlbumEnrichmentProvider,
)
from src.infrastructure.connectors.musicbrainz.client import MusicBrainzAPIClient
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


class TestSearchByName:
    async def test_hits_carry_what_agreement_reads(self, serve: Serve):
        client, requests = serve(_live("release_group_search"))
        query = AlbumQuery("Nevermind", "Nirvana")

        answers = await MusicBrainzAlbumEnrichmentProvider(
            client
        ).search_release_groups([query])

        (request,) = requests
        assert request.url.path == "/ws/2/release-group"
        assert (
            request.url.params["query"]
            == '(releasegroup:"Nevermind" AND artist:"Nirvana")'
        )
        assert answers.unanswered == frozenset()
        assert [
            (
                hit.title,
                hit.primary_credit,
                hit.album_type,
                hit.secondary_types,
                hit.first_release_date and hit.first_release_date.date().isoformat(),
            )
            for hit in answers.found[query]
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

    async def test_a_batch_is_one_search_and_quotes_cannot_break_out_of_it(
        self, serve: Serve
    ):
        client, requests = serve({"release-groups": []})
        queries = [AlbumQuery('The "Swim"', "Caribou"), AlbumQuery("Kid A", "AC\\DC")]

        answers = await MusicBrainzAlbumEnrichmentProvider(
            client
        ).search_release_groups(queries)

        (request,) = requests
        assert request.url.params["query"] == (
            '(releasegroup:"The \\"Swim\\"" AND artist:"Caribou")'
            ' OR (releasegroup:"Kid A" AND artist:"AC\\\\DC")'
        )
        assert answers.found == {query: [] for query in queries}

    async def test_a_body_without_groups_is_no_hits(self, serve: Serve):
        client, _ = serve({})

        assert await client.search_release_groups("anything") == []


class TestSearchByBarcode:
    async def test_a_release_leads_to_its_group_under_one_spelling_of_the_code(
        self, serve: Serve
    ):
        """And a bootleg with the same barcode leads to another."""
        client, requests = serve(_live("release_search_by_barcode"))

        answers = await MusicBrainzAlbumEnrichmentProvider(client).find_by_barcode([
            "720642442524",
            "634904078164",
            "000000000017",
        ])

        (request,) = requests
        assert request.url.path == "/ws/2/release"
        assert (
            request.url.params["query"]
            == "barcode:(720642442524 OR 634904078164 OR 000000000017)"
        )
        (ok_computer,) = answers.found["634904078164"]
        assert (
            ok_computer.title,
            ok_computer.primary_credit,
            ok_computer.album_type,
            ok_computer.edition_titles,
        ) == ("OK Computer", "Radiohead", "album", ("OK Computer",))
        # Editors pad the same barcode differently.
        assert [group.title for group in answers.found["720642442524"]].count(
            "Nevermind"
        ) == 2
        assert {group.mbid for group in answers.found["720642442524"]} > {
            NEVERMIND_MBID
        }
        assert "000000000017" not in answers.found
        assert answers.unanswered == frozenset()


async def test_groups_are_read_by_id(serve: Serve):
    client, requests = serve(_live("release_group_search"))

    answers = await MusicBrainzAlbumEnrichmentProvider(client).get_release_groups([
        NEVERMIND_MBID,
        "rg-gone",
    ])

    (request,) = requests
    assert request.url.params["query"] == f"rgid:({NEVERMIND_MBID} OR rg-gone)"
    assert answers.found[NEVERMIND_MBID].first_release_date is not None
    assert "rg-gone" not in answers.found


class TestPages:
    @staticmethod
    def _serve_hits(serve: Serve, total: int):
        """``total`` groups, a page at a time."""

        def answer(request: httpx2.Request) -> httpx2.Response:
            offset, limit = (int(request.url.params[k]) for k in ("offset", "limit"))
            page = range(offset, min(offset + limit, total))
            return httpx2.Response(
                200, json={"release-groups": [{"id": f"rg-{n}"} for n in page]}
            )

        return serve(answer)

    @pytest.mark.parametrize(
        ("total", "requests_made", "read"),
        [(99, 1, 99), (100, 2, 100), (101, 2, 101), (900, 5, 500)],
    )
    async def test_every_page_is_read_up_to_a_limit(
        self,
        serve: Serve,
        monkeypatch: pytest.MonkeyPatch,
        total: int,
        requests_made: int,
        read: int,
    ):
        monkeypatch.setattr(
            "src.infrastructure.connectors.base.get_connector_rate_limiter",
            lambda _service: None,
        )
        client, requests = self._serve_hits(serve, total)

        hits = await client.search_release_groups("anything")

        assert len(requests) == requests_made
        assert [hit.id for hit in hits] == [f"rg-{n}" for n in range(read)]


type Ask = Callable[[MusicBrainzAPIClient], Awaitable[object]]


@pytest.mark.parametrize(
    ("ask", "nothing"),
    [
        (lambda client: client.search_release_groups("anything"), []),
        (lambda client: client.search_releases("anything"), []),
        (lambda client: client.search_artist("Caribou"), []),
        (lambda client: client.get_artist(NEVERMIND_MBID), None),
    ],
    ids=["release-groups", "releases", "artist-search", "artist"],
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
