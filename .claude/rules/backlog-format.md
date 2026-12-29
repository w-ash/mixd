---
paths:
  - "docs/backlog/**"
---
# Backlog Format

"The user wants X so that they can Y" is the unit of planning.

## Files
- `v0.X.x.md` is one minor version, `README.md` the roadmap and version matrix, `unscheduled.md` where a new idea starts, and `completed/` the archive of closed series.
- A handoff, findings memo, or other one-off record sits in the root with a true `Status:` line (`Active`, `Superseded`, or `Complete (YYYY-MM-DD)`). When its findings have moved to where they are used and its work has shipped, delete it: git keeps it.
- Status lives in one place. Where a hub's index tracks its parts, the other files link to it.
- Before you close a minor cycle or archive a series, read `.claude/skills/release/cycle-close.md`.

## Version file
It opens with a **User Workflow Context**: what the user does today, and where that breaks down. Each sub-version has **Goal**, **Context**, **What this unlocks**, **Persona**, and **Key Design Decisions**, and gives the user something they can try end to end. Work that nobody can try by hand belongs in the sub-version that shows it.

At the bottom of each feature, a **Post-Deploy Revisions** epic starts empty and gets one entry per revision: `- [x] **v0.7.6.1** (2026-05-02) — what changed`, then a **Why** and a **What** line.

## Story
```
- [ ] **Title: the user's need, not the mechanism**

    **Story**: Who wants what, and why, in enough detail to judge by.

    **Decisions**: The choice, "because" its effect on the user. One bullet each.

    **Spec**: Tables, endpoints, paths, signatures, numbers.

    **Tests**: (integration) The behavior that must fail when broken, one line each, with the layer that owns it. No counts.

    Effort: M | Dependencies: … | Status: Not Started
```

- The Story and the Decisions read without technical names, for a person who skims. Those names go in the Spec, for the session that builds it.
- Say each fact once, and write what will be, not how it came about.
- A number that may change (a limit, a timeout) is a starting point: say so. File no undecided "X or Y" as a spec.
- An epic isn't "Next" and isn't started until each story has a persona and a **Tests** block.
- Done: `- [x]` and `Status: Completed (YYYY-MM-DD)`, with a note of at most 60 words on facts and deviations. The rest goes in `CHANGELOG.md`.

## A story is a prompt
- Give a document that Claude will write a length limit, or it grows.
- Name the limit when the work may widen its own scope or start agents.
- Ask for checks of the world (production data, a source), not for checks of the session's own work, which it does unasked.

## Status in the README matrix
`🔜 Not Started`, `🔨 In Progress`, `🚀 Shipped` (by `/release`), `✅ Completed`. Only the user's word that a feature is stable makes it `✅ Completed`.

Effort is XS to XL, never time; split an XL. Dates are absolute.
