---
paths:
  - "docs/backlog/**"
  - "docs/web-ui/01-user-flows.md"
  - "CHANGELOG.md"
---
# Backlog Format

"The user wants X so that they can Y" is the atomic unit of planning. Every design decision traces back to a user goal.

## File Structure

- `docs/backlog/v0.X.x.md` — one file per minor version.
- `docs/backlog/README.md` — roadmap, version matrix, tech decisions.
- `docs/backlog/unscheduled.md` — uncommitted ideas (start new ideas here).
- `docs/backlog/completed/` — archive: minor series files only, indexed in its README. Never one-off records — those are drained and deleted, not archived.
- `CHANGELOG.md` (repo root) — canonical release log, one dated entry per ship (see Lifecycle).
- One-off records (handoffs, findings memos, migration records, research commissions) live in `docs/backlog/` root with a `Status:` header while active.

## Version File

Each `v0.X.x.md` opens with a **User Workflow Context** — what the user does today and where it breaks down — that every sub-version traces back to.

Each sub-version (`v0.X.Y`) ships a **complete, manually testable slice of user value**: the user can do something end-to-end they couldn't before. No manual test scenario = plumbing; fold it into a sub-version that ships UI/API/CLI.

Sub-version sections: **Goal** · **Context** · **What this unlocks** · **Persona** · **Key Design Decisions**.

## Story Format

<example>
- [ ] **Listening History Schema & Repository**

    **Story**: The user wants to see when and how often they've played
    each track so they can build playlists like "loved but forgotten"
    (starred tracks unplayed in 6 months). Years of Last.fm scrobbles
    must come in with original timestamps — a 2019 play shows as 2019,
    not the import date.

    **Decisions**:
    - `played_at` preserves source timestamp, not import date —
      flattening would make "unplayed in 6 months" return wrong results.
    - Append-only: the user wants an accurate play count; editing
      history would undermine trust.
    - Batch insert at scale (Last.fm exports hit 50k+ scrobbles).

    **Spec**:
    - `play_history` table: `id`, `user_id` (FK→users), `track_id`
      (FK→tracks, ON DELETE CASCADE), `played_at`, `source`, `created_at`
    - Indexes on `(user_id, track_id, played_at)` and `(user_id, played_at)`

    **Tests**:
    - (integration) Stored `played_at` equals the source timestamp, not the import time
    - (integration) A 10k-row batch insert stores exactly 10k rows for that user
    - (integration) Deleting a track removes its history rows

    Effort: M | Dependencies: Track Domain Model | Status: Not Started
</example>

**Story** = who/what/why, with enough detail for in-flight judgment. **Decisions** = non-obvious choices, user-rooted rationale. **Spec** = schema/API/technical. **Tests** = the behaviors that must fail when broken, one contract statement each, tagged with the owning layer (`.claude/rules/test-value.md`); never test counts or "unit + integration tests". Infra stories use **Story** to explain the user-facing capability they enable.

## Readability (problem-first, dual-reader)

An item is read by two audiences: a **human** skimming the roadmap (wants the user need fast, the solution left open) and **Claude** picking it up cold (wants the technical anchors or it re-derives them). Serve both by **altitude, not omission** — keep the *why* up top and demote the *how* down, never blend them.

- **Lead with the problem, never the mechanism.** The title and first Story clause name a persona need ("the *‹persona›* wants *‹X›* so they can *‹Y›*"), not a feature, file, or function. The `_User goal:_` line, if used, is hoisted to the lead — not stranded at the bottom where a skimmer never reaches it.
- **Resolve lead-vs-grounding by altitude.** Problem-first prose lives in **Story/Decisions**; every locked identifier, path, signature, endpoint, and magic number lives in **Spec/Notes**. Give Claude the anchor it needs to act, but never weave a constant into a narrative sentence.
- **Decisions = verdict + "because *‹user impact›*".** Lead each bullet with the choice, then the user-rooted reason. A bullet with no user-facing "because" is Spec material — move it.
- **State each load-bearing fact once.** "Already shipped in vX.Y" → Dependencies (or one `Already in place (vX.Y): …` line); reference it elsewhere, don't restate it. Repetition (the same "ported from X" / "already built" note 5×) is the dominant readability tax — and never weave past-tense archaeology into forward-looking planning prose.
- **Anchor as direction, not a frozen manifest.** Name the real ids/tables/endpoints once; frame constants (widths, TTLs, thresholds, rate limits, model versions) as "starting point, revisit" — especially in unscheduled items, where deep specs wait until scheduling. Decide before filing: no unresolved "X or Y" presented as spec; drop superlative roadmap framing.
- **Make it skimmable.** Split walls of text into Story/Decisions/Spec/Tests; bullet blast-radius / tool-coverage lists instead of inline run-ons; bold the load-bearing constraint at the *start* of its bullet. Push doc-bug asides and incident IDs to a pointer into the design/findings doc. Group pure hygiene/refactor items under a labeled subhead so skimmers can skip them and Claude can still find them.
- **Definition of ready.** A milestone may not be named "Next" in the README (nor start implementation) until every epic in its file has a persona-anchored **Story** and a **Tests** block. A file still on an older schema carries a `> ⚠️ needs story-format upgrade` banner until retrofitted.

## Writing for the implementing session

An epic is a prompt. It is handed to a session that already verifies its own work, delegates readily, writes long, and expands scope when the brief is open-ended. Write against those defaults, not around them.

- **Claude-authored deliverables carry a ceiling, not just a floor.** Any epic whose Spec names a document Claude will write (findings memo, audit report, census) states a length budget on the Deliverable line — per-section word cap, per-check exemplar cap, "no executive summary or restated methodology". Completeness criteria ("every question answered with a citing table") set the floor; with no stated ceiling the floor wins locally and the doc bloats.
- **Say "the implementing session", not "an agent".** "Agent-executed" reads as *spawn subagents*. Where fan-out genuinely helps, name the cap and the split ("one investigator per check group, read-only"); where it doesn't, say so. Never spec a subagent whose job is checking the session's own work.
- **Don't spec self-verification.** "Double-check", "re-verify before reporting", "add a final verification step" compound with behavior the model already has and cost passes for nothing. Verifying *the world* — prod data against a code-level argument, a hypothesis against the source — is real work and stays. **Tests** blocks are deliverables, not self-verification; they are never the thing this bullet trims.
- **Bound any instructed scope expansion.** An epic may ask the session to extend its own checklist (the audit pattern), but must cap it: how many additions, read-only or not, proposed vs. executed. "This list is a floor" without a bound stacks on the model's own scope expansion.
- **Completion notes: ≤60 words.** Load-bearing facts and accepted spec deviations only; narrative belongs in `CHANGELOG.md`. Same rule as "state each load-bearing fact once" — a note that re-derives the whole implementation is archaeology in forward-looking prose.

## Post-Deploy Revisions epic (required per feature)

Every feature file reserves a placeholder epic at the bottom — **Post-Deploy Revisions** — that accumulates work discovered during prod testing. Starts empty; entries are added as each revision ships (scheme in `version-management`). Each entry maps to a `<feature>.<N>` tag; the conventional-commit prefix (`fix:` / `feat:` / `refactor:`) carries the nature of the work.

<example>
#### Post-Deploy Revisions

- [x] **v0.7.6.1** (2026-05-02) — fix Spotify rate-limit backoff on playlist pagination

    **Why:** Prod testing on a 12k-track playlist hit a 429 that wasn't retried; import stalled at 3,200 tracks.
    **What:** Exponential backoff + capped retry in `spotify/operations.py`. Regression test covers the 429 + eventual-success path.

- [x] **v0.7.6.2** (2026-05-05) — surface pre-import track-resolution preview

    **Why:** Real-world imports revealed that low-overlap playlists surprised users with many unresolved tracks.
    **What:** New `POST /connectors/spotify/playlists/import/preview` + dialog column. Originally a v0.7.6 epic; shipped as a revision because the need only became concrete with prod data.
</example>

When the feature closes (`🚀 Shipped` → `✅ Completed`), the epic freezes as the full revision history.

## Lifecycle

### Story states

`- [ ]` pending → `- [x]` with `Status: Completed (YYYY-MM-DD)`. `/release` reconciles first-ship changes against planned stories; revisions land in Post-Deploy Revisions (unless one happens to close a pre-existing story).

### Feature status (README version matrix)

| Status | Meaning | Set by |
|---|---|---|
| `🔜 Not Started` | Planned, no code yet | Manual |
| `🔨 In Progress` | Actively being built | Manual when implementation starts |
| `🚀 Shipped` | Deployed to prod, may still revise | `/release` on first ship |
| `✅ Completed` | User confirmed stable, moved on | Manual after user's OK |

**`/release` never writes `✅ Completed`.** That transition only happens when the user explicitly confirms a feature is stable.

### Release log

`CHANGELOG.md` at the repo root is the canonical release log. Every ship — feature or revision — gets a dated `## [0.X.Y(.R)] — YYYY-MM-DD` entry: **lead sentence = user benefit** (what the user can do now), technical bullets after, closing with a link to the version file section. The README narrative keeps only 1–3 lines per ship (bold version + date + one-sentence benefit + changelog link), and only for the **current + previous** minor cycle — older lines are deleted at cycle close (their content lives in `CHANGELOG.md` + the archived version files).

### Cycle-close ritual (the only archival path)

A minor series archives **wholesale** — `git mv` all its files (a series may span several: `v0.7.0-1.md`, `v0.7.6.md`, …) to `docs/backlog/completed/`, as-is, never restructured, never per-feature, only when every feature in it is `✅ Completed`. Archival happens at cycle close or not at all: when the first feature of a new minor cycle ships (`vX.(Y+1).0`), the same session must:

1. Ask the user which of the previous cycle's `🚀 Shipped` features they confirm `✅ Completed`.
2. If that closes the whole series: archive it now — `git mv` all its files to `completed/`, update the `completed/README.md` index, re-point README matrix links.
3. Sweep one-off records (below): delete every record whose findings are drained and whose work has shipped — handoffs, findings memos, migration records alike.
4. Trim the README narrative per the release-log retention rule above.

`scripts/check_backlog.py` (version-bump bar) flags drift: broken links, stale archive index, all-✅ series left in root.

### One-off records

Handoffs, findings memos, migration records, and research commissions carry a `Status:` header line — `Active` / `Superseded` / `Complete (YYYY-MM-DD)`. They live in `docs/backlog/` root while active; `completed/` is for version series files only and never holds records.

**Every one-off record is ephemeral** — working state, not history. A record's job is to be *drained*: its findings become backlog entries, rule text, code comments, or config rationale that live where the next reader will actually look. When the last live claim has moved out and the work has shipped, **delete the file** — git history is its archive. Convert any inbound links to backticked-filename prose (name the file so `git log --diff-filter=D` can find it), and inline any identifier the doc defined that shipped code or specs still cite.

The `Status:` header is what makes this checkable, so it must stay true: it names what has shipped from the record and what is still live. A header that still lists shipped milestones as pending is the drift that keeps dead docs alive. Re-read it whenever a milestone it names ships — a record stays only while some unshipped milestone or live code genuinely cites it.

### Campaign hubs

A campaign hub (e.g. `fable-sweep/`) tracks per-spoke status in exactly one place: the hub README's index. Spoke files and the version-schedule file link to that index rather than duplicating status lines — the v0.8.12–17 sweep hand-synced three copies of the same status and drifted.

## Conventions

- **Effort**: XS trivial | S 1-2 areas | M cross-module | L architectural | XL/XXL break down. Never time-based.
- **Effort tier** (reasoning depth — sized independently of Effort, which sizes blast radius): docs, bookkeeping, single-file and mechanical retrofits → `low`–`medium`; standard M epics (use case + repo + surface) → `high`, the default; L/XL multi-file implementation, migrations, and audit runs → `xhigh`. Not a per-epic field — infer it from the epic's shape.
- **Dates**: absolute ("Thursday" → "2026-03-20").
- **New ideas** land in `unscheduled.md` first.
- **User flows** (`docs/web-ui/01-user-flows.md`): numbered flow sections (`## N. Area` → `### N.M Title`), each with **Trigger / Steps / Backend calls / Edge cases** and a per-endpoint Status token. (Not a `US-AREA-N` prefix.)
