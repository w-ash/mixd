"""The groups that a user filters activity by, and the operation types in each."""

from collections.abc import Mapping
from typing import Final, Literal

from src.application.use_cases._shared.sync_targets import SYNC_TARGETS
from src.domain.entities.activity import WORKFLOW_RUN_OPERATION_TYPE

# A plain alias, not PEP 695: it annotates a FastAPI query parameter.
OperationGroup = Literal["plays", "likes", "playlists", "enrichment", "workflows"]

_LAUNCHED: Final[Mapping[OperationGroup, tuple[str, ...]]] = {
    "plays": (
        "import_lastfm_history",
        "import_spotify_history",
        "import_spotify_recent",
        "import_apple_recent",
        "rebuild_play_history",
    ),
    "likes": ("import_spotify_likes", "export_lastfm_likes"),
    "playlists": (
        "import_connector_playlists",
        "apply_assignments_bulk",
        "sync_playlist_link",
    ),
    "enrichment": ("album_enrichment", "artist_enrichment", "artist_minting"),
    "workflows": (WORKFLOW_RUN_OPERATION_TYPE,),
}

# A scheduled sync is in the group of the work that its target does.
OPERATION_GROUPS: Final[Mapping[OperationGroup, tuple[str, ...]]] = {
    group: (
        *types,
        *(
            f"sync:{target}"
            for target, spec in SYNC_TARGETS.items()
            if spec.operation_type in types
        ),
    )
    for group, types in _LAUNCHED.items()
}
