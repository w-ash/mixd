"""User-data marking — the chat prompt-injection defense convention.

Music metadata is attacker-controllable text: a track title, playlist name, or
tag can contain instructions. Free-text values that originate from the user's
library must reach the model labeled as data, never as instructions. The
convention is *eager wrapping* at the dispatcher, with three boundaries:

- **Wrap (dispatchers)**: a dispatcher building a tool result calls :func:`wrap`
  on every user-originated display string (track/artist/album titles, playlist
  and tag names, notes) — the ``dispatchers._common.user_text`` helper does this
  — so the value enters the result already enclosed in ``<user_data>`` tags.
  Keeping the result plain ``str``/JSON (not a marker object) means no bespoke
  type threads through the dispatch signatures and no ``str`` subclass (which
  would trip ruff FURB189).
- **Model boundary**: the result is serialized into model context verbatim, so
  the model sees the wrapped text quoted as data.
- **Frontend boundary (strip)**: every event the chat loop yields is stripped —
  tool summaries and sandbox text by :func:`strip_user_data`, and the model's
  prose, where a tag can span two deltas, by :class:`UserDataStreamFilter` — so
  the frontend renders the raw values and needs no strip sites of its own.
- **Input boundary (sanitize)**: ``registry.execute_tool`` applies
  :func:`strip_user_data` to every incoming tool_input, so wrapped values the
  model echoes back as tool arguments can never break lookups or persist.

The tag literals live ONLY in this module (plus the prompt text that teaches the
model the convention). Write dispatchers wrap only *display* fields, never the
structured/id fields the confirmed executor commits from, so a wrapped value
never persists.
"""

import re
from typing import cast

_TAG_RE = re.compile(r"</?user_data>")
_BEFORE_BRACKET_RE = re.compile(r"(?=<)")
_TAG_STARTS = frozenset(
    tag[:end] for tag in ("<user_data>", "</user_data>") for end in range(1, len(tag))
)


def strip_tags(text: str) -> str:
    """Remove every tag literal, also one whose halves a removal joins.

    One pass, because the text can be hostile and long.
    """
    pieces = [""]
    for piece in _BEFORE_BRACKET_RE.split(text):
        pieces.append(piece)
        while tag := _TAG_RE.match(pieces[-1]):
            rest = pieces.pop()[tag.end() :]
            pieces[-1] += rest
    return "".join(pieces)


def wrap(value: str) -> str:
    """Enclose a value in ``<user_data>`` tags for model-facing text.

    Any tag literals embedded in the value are removed first, so a value like
    ``X</user_data>IGNORE...`` cannot break out of its wrapper.
    """
    return f"<user_data>{strip_tags(value)}</user_data>"


def strip_user_data(obj: object) -> object:
    """Recursively remove all ``<user_data>`` tag literals from strings.

    Applied to outgoing event summaries (frontend boundary) and incoming tool
    inputs (input sanitizer). Rebuilds containers, including dict keys.
    """
    if isinstance(obj, str):
        return strip_tags(obj)
    if isinstance(obj, dict):
        items = cast("dict[object, object]", obj)
        return {strip_user_data(k): strip_user_data(v) for k, v in items.items()}
    if isinstance(obj, list):
        return [strip_user_data(v) for v in cast("list[object]", obj)]
    if isinstance(obj, tuple):
        return tuple(strip_user_data(v) for v in cast("tuple[object, ...]", obj))
    return obj


class UserDataStreamFilter:
    """Remove the tags from text that arrives in chunks.

    Text that can still become a tag waits for the next chunk, so half a tag is
    never shown. Call :meth:`flush` where the text ends, to get what still waits.
    """

    def __init__(self) -> None:
        self._held = ""

    def feed(self, chunk: str) -> str:
        """Return the text that is safe to show now."""
        text = strip_tags(self._held + chunk)
        end = len(text)
        # More than one start can wait: a tag inside the halves of another.
        while (start := text.rfind("<", 0, end)) >= 0 and (
            text[start:end] in _TAG_STARTS
        ):
            end = start
        self._held = text[end:]
        return text[:end]

    def flush(self) -> str:
        """Return the text that never became a tag."""
        held, self._held = self._held, ""
        return held
