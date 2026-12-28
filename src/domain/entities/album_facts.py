"""What a service states about an album besides its name, id and credits."""

from collections.abc import Iterable

from attrs import define, field


@define(frozen=True, slots=True)
class AlbumCover:
    """The address of one cover image, and its width in pixels where stated."""

    url: str
    width: int | None = None


def cover_url(
    covers: Iterable[AlbumCover], *, min_width: int | None = None
) -> str | None:
    """The address of one of the covers, or None when there are none.

    The largest one, or with ``min_width`` the smallest one at least that wide.
    When none is that wide, the largest again. A cover with no stated width ranks
    last.
    """
    largest_first = sorted(covers, key=lambda cover: cover.width or 0, reverse=True)
    if not largest_first:
        return None
    if min_width is not None:
        wide_enough = [c for c in largest_first if (c.width or 0) >= min_width]
        if wide_enough:
            return wide_enough[-1].url
    return largest_first[0].url


@define(frozen=True, slots=True, kw_only=True)
class AlbumFacts:
    """The facts that a song's payload can state too. Each is empty when it doesn't.

    ``format`` is what the service calls the album, in lower case: "album",
    "single", "ep", "compilation". ``release_date`` is the service's own text:
    "1997", "1997-05" or "1997-05-21".
    """

    format: str | None = None
    release_date: str | None = None
    covers: tuple[AlbumCover, ...] = field(default=(), converter=tuple)
