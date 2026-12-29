---
paths:
  - "pyproject.toml"
  - "docs/backlog/README.md"
---
# Version Management

The version lives only in `pyproject.toml`, as `major.minor.feature.revision`. The first release of a planned feature raises the third number; every release of it after that, of any size, raises the fourth. `.postN` is not used.

`/release` raises it: the steps are in `.claude/skills/release/shapes.md`. The running app reads the installed package's version, so a new number shows only after `uv sync`.
