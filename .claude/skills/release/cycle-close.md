# Close a minor cycle

When the first feature of a new minor cycle ships (`vX.(Y+1).0`), or when the user closes out the last feature of a series. A series is archived whole or not at all.

1. Ask the user which `🚀 Shipped` features of the previous cycle they confirm as `✅ Completed`.
2. If that closes the series, `git mv` all its files (a series can span several) to `docs/backlog/completed/` as they are, add them to the `completed/README.md` index, and point the README matrix links there.
3. Delete each one-off record whose findings have moved out and whose work has shipped. Turn links to it into its file name in backticks, so that `git log --diff-filter=D` finds it, and copy any identifier that code or specs still cite.
4. In the README's "Shipped" list, keep the current and the previous cycle. `CHANGELOG.md` has the rest.
5. Run `uv run python scripts/check_backlog.py`, which finds broken links, a stale index, and a finished series left in the root.
