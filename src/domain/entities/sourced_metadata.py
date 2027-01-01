"""Where a rating or a tag comes from: the user's hand, a service, or a playlist rule."""

from typing import Final, Literal

type MetadataSource = Literal["manual", "service_import", "playlist_assignment"]

# Which of two stored ratings a merge of two songs keeps. Higher wins.
SOURCE_PRIORITY: Final[dict[MetadataSource, int]] = {
    "service_import": 0,
    "playlist_assignment": 1,
    "manual": 2,
}
