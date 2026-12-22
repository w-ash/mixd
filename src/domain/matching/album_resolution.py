"""Which album titles name the same album.

An edition is the same album on another pressing: a remaster, a deluxe or
anniversary edition, a mono mix. A re-recording, a concert, or a remix album is
a different work. The rule errs toward two albums: a wrong split can be joined
later by its release group, and a wrong merge cannot be undone.

Migration 068 carries a frozen SQL copy of :func:`album_identity_key` in
``persistence/database/backfills.py``;
``tests/integration/repositories/test_album_backfill.py`` pins the two to each
other.
"""

import re
from typing import Final

from src.domain.matching.text_normalization import normalize_for_comparison

# The words that say "edition". One of them must be in the qualifier.
_EDITION: Final = (
    r"(re-?master(s|ed|ing)?|deluxe|expanded|anniversary|bonus|re-?issued?|mono|"
    r"stereo|(special|limited|legacy|definitive|collector\W?s)\s+editions?)"
)
# The words that may stand beside them. Any other word ("live", "Taylor's")
# makes the qualifier part of the title.
_BESIDE_EDITION: Final = (
    r"(\d+(st|nd|rd|th)?|the|and|with|original|super|special|limited|legacy|"
    r"definitive|collector\W?s|editions?|versions?|album|recordings?|"
    r"digital(ly)?|newly|tracks?|mix|master)"
)
_BETWEEN: Final = r"[\s,/&+:-]+"
_QUALIFIER: Final = (
    rf"({_BESIDE_EDITION}{_BETWEEN})*{_EDITION}"
    rf"({_BETWEEN}({_EDITION}|{_BESIDE_EDITION}))*"
)
_BRACKETED_QUALIFIER: Final = re.compile(
    rf"\s*[(\[]\s*{_QUALIFIER}\s*[)\]]", re.IGNORECASE
)
_DASHED_QUALIFIER: Final = re.compile(
    rf"\s+[-\u2013\u2014]\s*{_QUALIFIER}\s*$", re.IGNORECASE
)


def strip_edition_qualifiers(title: str) -> str:
    """Remove edition qualifiers from an album title, in brackets or after a dash.

    A title that is nothing but a qualifier stays as it is. Every run of
    whitespace becomes one space.

    >>> strip_edition_qualifiers("Nevermind (30th Anniversary Super Deluxe Edition)")
    'Nevermind'
    >>> strip_edition_qualifiers("1989 (Taylor's Version) [Deluxe]")
    "1989 (Taylor's Version)"
    >>> strip_edition_qualifiers("Live at Leeds (Live / Remastered)")
    'Live at Leeds (Live / Remastered)'
    """
    spaced = " ".join(title.split())
    without_brackets = _BRACKETED_QUALIFIER.sub("", spaced)
    return _DASHED_QUALIFIER.sub("", without_brackets).strip() or spaced


def album_identity_key(title: str, primary_credit: str) -> tuple[str, str]:
    """The key two editions of one album share: the title and who it is by.

    The title keeps its punctuation, because it can be the whole title ("÷",
    "(II)"). An album with no single artist has no such key: its service album
    id identifies it.
    """
    return (
        strip_edition_qualifiers(title).lower(),
        normalize_for_comparison(primary_credit) or primary_credit.lower(),
    )
