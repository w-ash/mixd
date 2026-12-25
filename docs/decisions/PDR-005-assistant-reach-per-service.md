# PDR-005: What the Assistant May Read and Do on a Service

**Status**: Open — leaning: nothing new on Spotify or Discogs in v0.13 (2026-12-25, unconfirmed by owner)

**Question**: Which data and controls of a connected service does mixd's assistant, in the app and over MCP, get?

**Why it matters / blast radius**: Since v0.9.1 the rule has been "anything the app can do, the assistant can do", and CI enforces it. Services now write terms about assistants, so the rule needs a limit that is set per service and stated once. The answer decides whether Now Playing and the record collection become tools, and what the existing tools may return.

**Decide-by trigger**: **7 January 2027**, when Spotify's new policy takes effect, for the tools that exist. For new tools: before v0.13.2 ships.

**Do-nothing default**: The existing tools stay as they are. The new use cases of v0.13.2 (what plays, its buttons) and v0.13.4 (the collection) go into `BLACKLISTED_USE_CASES`, with this record as the reason.

## Dimensions

| Dimension | Full parity | A limit per service | No assistant for service data |
|---|---|---|---|
| What the user can ask for | Everything | Everything except the named parts | Only questions about mixd itself |
| Risk to the service's API access | Highest | Lower | None |
| How it is kept | CI, as today | CI: the classification names the reason | The tool registry shrinks to workflows and settings |

## Evidence ledger

| Date | Type | Source | What it shows | Supports | Strength/caveat |
|---|---|---|---|---|---|
| 2026-12-25 | [S] | [Spotify Developer Policy](https://developer.spotify.com/policy), in force 2027-01-07, III.3 | "Do not create an agent or assistant (including any AI agent or AI assistant) or any SDA that enables a user to control Spotify with their voice, eyes, haptics, or any other gesture or biological output" | A limit, or none | Official. It can be read as all assistants, or as those that control Spotify; `re-verify` |
| 2026-12-25 | [S] | the same, III, last item | Forbids to "train a machine learning or AI model or otherwise ingest Spotify Content into a machine learning or AI model" | None, if song data in a prompt is "ingesting" | Official; not explained there; `re-verify` |
| 2026-12-25 | [S] | [Discogs API terms](https://support.discogs.com/hc/en-us/articles/360009334593-API-Terms-of-Use) of 2025-05-27 | Username and collection are "Restricted Data", not to be passed to third parties | A limit | Read in an archive copy of 2026-12-02; the live page refused the fetch; `re-verify` |

## What would change my mind

- **Toward full parity**: Spotify explains that a typed assistant over the user's own library is not meant.
- **Toward no assistant for service data**: a warning from a service, or a reading of III that leaves no room.

## Scale ladder

- **One user, own keys**: the default above.
- **Invited users (v1.0.0)**: the answer has to be settled, because the operator's app then carries other people's accounts.

## History

- 2026-12-25 — Opened while the v0.13 plan was rebuilt. The plan had made Spotify's playback buttons assistant tools without a confirmation step.
