"""What `mixd` prints when a command raises."""

from unittest.mock import patch

import pytest

from src.interface.cli import app as cli


def test_an_error_with_brackets_is_printed_as_it_is(capsys: pytest.CaptureFixture[str]):
    """Rich reads brackets as a style, and one that it can't close raises."""
    with patch.object(cli, "app", side_effect=RuntimeError("Foo [feat. Baz] [/b]")):
        assert cli.main() == 1

    assert "occurred: Foo [feat. Baz] [/b]" in capsys.readouterr().out
