"""What a service states about an album besides its name, id and credits."""

from attrs import define, field


@define(frozen=True, slots=True)
class AlbumCover:
    """The address of one cover image, and its width in pixels where stated."""

    url: str
    width: int | None = None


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
