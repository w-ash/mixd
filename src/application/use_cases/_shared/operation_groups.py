"""The groups that a user filters activity by, and the operation types in each."""

from collections.abc import Mapping
from typing import Final, Literal

from src.application.use_cases._shared.sync_targets import (
    sync_operation_type,
    sync_targets,
)
from src.domain.entities.activity import WORKFLOW_RUN_OPERATION_TYPE
from src.domain.entities.operations import SyncKind

# A plain alias, not PEP 695: it annotates a FastAPI query parameter.
OperationGroup = Literal["plays", "likes", "playlists", "artists", "workflows"]

SYNC_GROUPS: Final[Mapping[SyncKind, OperationGroup]] = {
    "plays": "plays",
    "likes": "likes",
    "likes_export": "likes",
}

_OTHER_WORK: Final[Mapping[OperationGroup, tuple[str, ...]]] = {
    "plays": ("import_play_file", "rebuild_play_history"),
    "likes": (),
    "playlists": (
        "import_connector_playlists",
        "apply_assignments_bulk",
        "sync_playlist_link",
    ),
    "artists": ("artist_minting",),
    "workflows": (WORKFLOW_RUN_OPERATION_TYPE,),
}


def operation_types_in(group: OperationGroup) -> tuple[str, ...]:
    """Every operation type that the filter ``group`` shows."""
    return (
        *_OTHER_WORK[group],
        *(
            sync_operation_type(target)
            for target, spec in sync_targets().items()
            if SYNC_GROUPS[spec.kind] == group
        ),
    )
