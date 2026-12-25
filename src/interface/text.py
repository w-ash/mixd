"""Display helpers shared by the CLI and API presentation surfaces."""


def humanize_identifier(value: str) -> str:
    """Render a snake_case identifier as a title-cased label.

    ``rebuild_play_history`` -> ``Rebuild Play History``.
    """
    return value.replace("_", " ").title()
