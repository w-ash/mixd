"""Every script still loads.

Some check at import that the application still has the values they rely on. The type
checker finds a call or a name that is gone, but not that.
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
