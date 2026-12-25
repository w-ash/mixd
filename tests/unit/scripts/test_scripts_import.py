"""Every script still finds the names that it imports from the application.

Nothing else reads the scripts: the type checker covers ``src/`` only.
"""

import importlib
from pathlib import Path

import pytest

_SCRIPTS = sorted(
    path.stem for path in (Path(__file__).parents[3] / "scripts").glob("*.py")
)


@pytest.mark.parametrize("name", _SCRIPTS)
def test_it_imports(name: str) -> None:
    script = importlib.import_module(f"scripts.{name}")

    assert script.__file__ is not None
    assert Path(script.__file__).stem == name
