# Project Mixd — Planning

**Current Version**: 0.13.4

**Next**: **[v0.13.5 — The Record Collection](v0.13.x.md#v0135-the-record-collection)**. The records on the shelf are on the albums in mixd: what you own, on what, and which pressing. Three stories of v0.13.0 are built and wait for the owner: the sign-in page (Neon and an iPhone), Sign in with Apple (Apple's keys and Neon), and the check whether Apple's feed loses plays (three songs on a phone). Six decisions for the owner stand at the top of [v0.13.x](v0.13.x.md#decisions-for-the-owner); the plan follows the recommended answers. Open residue carried forward: whether `uq_tracks_user_isrc` should constrain a reference-only field ([findings](v0.10.3-audit-findings.md)); the PLR0913/0917 flip ([spoke 26](fable-sweep/26-ratchet-closeout.md)); `docker-compose.yml` launches uvicorn without `--timeout-graceful-shutdown`; lock contention surfaced only in logs; and the demand-gated candidates (conversation persistence, memory tool, subagent fan-out, chat-voices toggle).

## Shipped — current cycle (v0.9.x–v0.11.x)

Canonical release log: [CHANGELOG.md](../../CHANGELOG.md) (all ships, full entries). This narrative keeps one line per ship for the current + previous minor cycle only; older lines are pruned at cycle close.

- **v0.13.4** (2027-01-01) — Rate a song once and your services follow; playlists can rate and tag songs, and the track page starts with the song. [changelog](../../CHANGELOG.md#0134--2027-01-01)
- **v0.13.3.1** (2026-12-28) — On a developer's machine, commands use the local database unless told otherwise. [changelog](../../CHANGELOG.md#01331--2026-12-28)
- **v0.13.3** (2026-12-28) — A bar shows the song that Spotify plays on any of your devices; pause, skip, tag and rate it there. [changelog](../../CHANGELOG.md#0133--2026-12-28)
- **v0.13.2** (2026-12-27) — A workflow can write its playlist to Apple Music, and Apple Music playlists come into mixd; Spotify playlists end in the right order, a run names the songs that didn't arrive, and an album that two services have is one. [changelog](../../CHANGELOG.md#0132--2026-12-27)
- **v0.13.1.1** (2026-12-26) — The address of an account can be changed, with a code to the new one and the password; other devices sign in again. [changelog](../../CHANGELOG.md#01311--2026-12-26)
- **v0.13.1** (2026-12-26) — Hearts on Apple Music come into mixd and likes go out to it, with a question before many are sent; Apple accepts mixd's own requests again, Apple Music's plays are looked for while you listen, and plays that found no song get another try. [changelog](../../CHANGELOG.md#0131--2026-12-26)
- **v0.13.0.1** (2026-12-25) — Link Apple confirms your email address with a code first, and a problem with the sign-in service says what it is. [changelog](../../CHANGELOG.md#01301--2026-12-25)
- **v0.13.0** (2026-12-25) — Every service you connected says in one way whether it still works, every sync starts in one way, and no like stays behind on its way from Spotify or to Last.fm; mixd has its own sign-in page, ready for Sign in with Apple. [changelog](../../CHANGELOG.md#0130--2026-12-25)
- **v0.12.2.8** (2026-12-25) — No installed package has a known security hole any more, the list of dead Spotify ids holds only ids that Spotify doesn't know, and the plan for v0.13 is ready. [changelog](../../CHANGELOG.md#01228--2026-12-25)
- **v0.12.2.7** (2026-12-25) — An act with two Spotify pages is shown as one artist, by itself when MusicBrainz proves it and by your answer when it doesn't; different acts that share a name are told apart; every answer can be undone, and nothing is merged. [changelog](../../CHANGELOG.md#01227--2026-12-25)
- **v0.12.2.6** (2026-12-25) — An artist's page shows all of that artist's songs: about 12,500 songs that only named their artists get linked at the end of the next import, and seven artists that had another artist's name get their own. [changelog](../../CHANGELOG.md#01226--2026-12-25)
- **v0.12.2.5** (2026-12-24) — `orjson`, which has four open security advisories and no fixed version, is gone; Python's own `json` writes every JSON value that mixd stores. [changelog](../../CHANGELOG.md#01225--2026-12-24)
- **v0.12.2.4** (2026-12-24) — Opening an album, an artist, or a list of them looks up what is missing and fills it in, in batches and without a reload; the Enrich runs, their cards and the assistant's tools for them are gone. [changelog](../../CHANGELOG.md#01224--2026-12-24)
- **v0.12.2.3** (2026-12-24) — The library shows and counts the songs you played, liked, rated, tagged or saved, and keeps the rest one click away; every song goes on the album that any of its services names, at the end of each import; albums open on most plays. [changelog](../../CHANGELOG.md#01223--2026-12-24)
- **v0.12.2.2** (2026-12-23) — Signing in opens the page you came for; artists show their plays, most played first; Activity lists every long-running process, live and filterable by type; one click enriches the whole library and never blocks a deploy; months in the plays chart read as months. [changelog](../../CHANGELOG.md#01222--2026-12-23)
- **v0.12.2.1** (2026-12-23) — Name matches between different songs are refused; playlists of thousands of tracks edit without lag; tagging and other writes work at their full size; one deploy command that waits for CI and for running imports; Python 3.15 and every dependency current. [changelog](../../CHANGELOG.md#01221--2026-12-23)
- **v0.12.2** (2026-12-22) — First-class albums: browse the albums your tracks are on, open one to see its cover, its tracks in order and each service's edition, and move between artist, album and track; `mixd albums enrich` identifies them on MusicBrainz and fills in the rest from Spotify. [changelog](../../CHANGELOG.md#0122--2026-12-22)
- **v0.12.1.6** (2026-12-22) — Row-level security that can enforce: the app gets its own database role, limited to one user's rows, while migrations and cross-user work keep the owner's; service playlists are shown only to the account that can open them; first playlist imports and withheld tracks no longer go wrong. [changelog](../../CHANGELOG.md#01216--2026-12-22)
- **v0.12.1.5** (2026-12-22) — Star, tag, or file tracks from the Library, one or many; move playlist tracks by keyboard, menu, or drag, and edit names in place, all with Undo; search and sort Playlists; approval cards name what they act on; readable contrast and tables that fit. [changelog](../../CHANGELOG.md#01215--2026-12-22)
- **v0.12.1.4** (2026-12-05) — Dependency-freshness sweep: 71 Python and 34 web packages to current (majors: `anthropic` 2, `sqlalchemy` 2.1, `@xyflow/react` 13, `msw` 3, `jsdom` 31), and `main`'s CI green again after an Apple Music token test expired with the calendar. [changelog](../../CHANGELOG.md#01214--2026-12-05)
- **v0.12.1.3** (2026-10-17) — A "TEED" scrobble lands on the "Totally Enormous Extinct Dinosaurs" track already in your library, a playlist-sourced workflow can filter by favorite artists again, and the Library and Artists pages share one search block; underneath, the test-value standard and the audited suite (7,600 tests that each catch a nameable bug) are on `main`. [changelog](../../CHANGELOG.md#01213--2026-10-17)
- **v0.12.1.2** (2026-10-15) — Artist read paths: sorting `/artists` by track count runs one grouped count instead of one per candidate row plus a page recount, and playlist sync, likes sync and plays stop loading artist credit rows they never read. [changelog](../../CHANGELOG.md#01212--2026-10-15)
- **v0.12.1.1** (2026-09-26) — `mixd artists mint`: a library imported before v0.12.1 gets its artists without re-importing — a resumable pass feeds the stored connector credits through the same minter the import path uses. [changelog](../../CHANGELOG.md#01211--2026-09-26)
- **v0.12.1** (2026-09-25) — First-class artists: every artist in your library is a page you can open, favorite and filter workflows by, minted from the ids your imports already carry and enriched from MusicBrainz with aliases and links to every connected service; artist credits are typed on both the canonical and the connector side, and the API now revalidates every read by default so a write never shows stale. [changelog](../../CHANGELOG.md#0121--2026-09-25)
- **v0.12.0.3** (2026-09-19) — Dependency-freshness sweep: 44 Python and 28 web packages to current (three web majors — vitest 5, eventsource-parser 4, `@neondatabase/auth` 0.5.0-beta, which closes the ten `better-auth` Dependabot alerts), pnpm 12, Playwright 1.63, setup-uv v10, Python 3.14.7; `jsdom` 30.1.0 held on an upstream focus-event regression. [changelog](../../CHANGELOG.md#01203--2026-09-19)
- **v0.12.0.2** (2026-09-18) — Track-stack pre-flight, tranche 2: a track's service ids live only in its mappings (the denormalized `spotify_id`/`mbid` columns are gone, so a Spotify id the library already knows can never block an import), every row carries its tenant, likes are presence rows, one planner decides every reuse-or-create, and the model and mapping-repository code the artist and album stacks will copy is split and generic. [changelog](../../CHANGELOG.md#01202--2026-09-18)
- **v0.12.0.1** (2026-09-17) — Track-stack pre-flight, tranche 1: which service id is a track's primary is decided when it is written, never when it is looked at; `match_method`/`origin` are constrained domain vocabularies with a repair command; one keyset-sort declaration serves every paged list. [changelog](../../CHANGELOG.md#01201--2026-09-17)
- **v0.12.0** (2026-09-14) — Entity representation census: how six services represent artists and albums, measured on 51 artists and 33 albums from the library — MusicBrainz and Discogs are the only alias surfaces and disagree on which name is primary, the library's album strings are Spotify edition names that never match a work-level entity, Various Artists is six unrelated sentinels, and MusicBrainz url-rels already link nearly every sampled artist to every other service (docs-only, no deploy artifact). [changelog](../../CHANGELOG.md#0120--2026-09-14)
- **v0.11.7** (2026-09-06) — The Sync page refuses a run the server would refuse and says why, a playlist import keeps every pick made under an earlier search, progress and chat streams are typed end to end, and the frontend's per-connector knowledge lives in one table: the web sweep that completes the v0.11.4–v0.11.6 series, with the API contract extended wherever the browser used to guess. [changelog](../../CHANGELOG.md#0117--2026-09-06)
- **v0.11.6.1** (2026-09-05) — Every workflow node's settings are declared once and the editor, the assistant, the validator, and the run all read the same declaration: play-history metrics and window are editable in the UI, combiners read their inputs from the graph, a deleted input no longer strands a hidden setting that blocks save, and a saved sort direction shows the way it runs. [changelog](../../CHANGELOG.md#01161--2026-09-05)
- **v0.11.6** (2026-09-03) — A workflow run no longer dies to a lock timeout while an import is running, and a tag filter on "drum & bass" matches nothing instead of aborting the run: writers serialise at the source, use cases ask connectors what they can do instead of probing, and transforms are pure domain code. [changelog](../../CHANGELOG.md#0116--2026-09-03)
- **v0.11.5** (2026-08-28) — Big imports run faster and every service's rate budget is honestly enforced: Apple catalog lookups go concurrent, Last.fm cross-discovery batches its round trips, dead sleep time is gone, and the six connectors now share one write pipeline, one match workflow, and one request pacer — so the next connector is thin adapters, not a seventh copy. [changelog](../../CHANGELOG.md#0115--2026-08-28)
- **v0.11.4** (2026-08-27) — Anything you do now shows up everywhere it should without a reload: connect a service, finish an import, save a workflow, and every surface that displays the result refreshes itself, because what an action changed is declared once instead of guessed at forty call sites. [changelog](../../CHANGELOG.md#0114--2026-08-27)
- **v0.11.3.2** (2026-08-23) — Connect shows connected immediately (connector status is never browser-cached) and Apple Music connects in-page — the only popup is Apple's own sign-in sheet. [changelog](../../CHANGELOG.md#01132--2026-08-23)
- **v0.11.3.1** (2026-08-23) — Connecting any service from the web works in production again: the OAuth state helpers now declare who they run as, satisfying the v0.10.4.1 safety guard. [changelog](../../CHANGELOG.md#01131--2026-08-23)
- **v0.11.3** (2026-08-22) — Tidal joins as the sixth catalog: connect with your own free Tidal app (browser or terminal), see your favorites acknowledged, and dead track ids follow Tidal's official replacement pointers into your library. [changelog](../../CHANGELOG.md#0113--2026-08-22)
- **v0.11.2** (2026-08-22) — Your Spotify connection now says what it needs: an aged-out grant shows a one-click Reconnect instead of failing silently, quota exhaustion is named instead of retried forever, and disconnecting states exactly what it removes — credentials go, your imported music stays. [changelog](../../CHANGELOG.md#0112--2026-08-22)
- **v0.11.1** (2026-08-22) — Discogs connects with a single pasted token and your collection shows up immediately — release-grade metadata groundwork for the entity work ahead. [changelog](../../CHANGELOG.md#0111--2026-08-22)
- **v0.11.0** (2026-08-22) — Apple Music listening flows into your canonical history: connect once in the browser and every Apple play lands beside your Spotify and Last.fm listens, deduplicated, with honest timestamps. [changelog](../../CHANGELOG.md#0110--2026-08-22)
- **v0.10.4.1** (2026-08-21) — Sorting your library by anything other than the default no longer stalls: every sort column now has an index behind it, and paging deep into a sorted list stays as fast as the first page. Artist sorting is withdrawn until artists are first-class. Plus a guard that stops a local command or a local web session from writing into the production database. [changelog](../../CHANGELOG.md#01041--2026-08-21)
- **v0.10.4** (2026-08-21) — Your listening history is finally something you can look at: a Plays page that scrolls your whole history newest-first with a chart you click to jump to any stretch of it, the actual plays behind the numbers on every track page, and a Library that opens on what you've been playing rather than row one of the alphabet — sortable and filterable by play count and recency. [changelog](../../CHANGELOG.md#0104--2026-08-21)
- **v0.10.3.6** (2026-08-20) — The play-history cleanup is done and verified: your history re-derived to the row, 132,273 plays unchanged. Plus two fixes to the repair scripts themselves — one would have inserted ~80,000 skipped plays into your history as real listens, the other reattached 34 plays to the wrong account. [changelog](../../CHANGELOG.md#01036--2026-08-20)
- **v0.10.3.5** (2026-08-16) — A playlist import no longer fails because your play history was importing at the same moment: the previous release's unidentified error turned out to be two imports colliding on the same track, which is now retried once wholesale instead of ground through track-by-track. Plus workflow preview stops claiming it writes nothing, and gets the run guards to match what it really does. [changelog](../../CHANGELOG.md#01035--2026-08-16)
- **v0.10.3.4** (2026-08-16) — Deploys stop taking twelve minutes and ending in a forced kill: the app's own signal handler had been displacing the web server's, so nothing ever told the process to stop. Plus a failing playlist import step no longer poisons its own transaction and buries the error that explains it. [changelog](../../CHANGELOG.md#01034--2026-08-16)
- **v0.10.3.3** (2026-08-15) — A song your library already knows keeps its place in the playlist you just imported, and a listen the export wrote down twice is counted once rather than admitted as two. Three defects from reviewing the previous two releases, plus a repair script that now refuses a third tenant's rows instead of quietly taking them. [changelog](../../CHANGELOG.md#01033--2026-08-15)
- **v0.10.3.2** (2026-08-11) — Merging two tracks no longer deletes the observations underneath them: the raw listening records move with the merge, so re-deriving your history reproduces it exactly. Found while building the repair for the audit's own findings, and invisible until a rebuild came back smaller. Plus the tenancy repair tooling, one report covering all 51 pending merges, and timestamp correction for plays imported before the API fix. [changelog](../../CHANGELOG.md#01032--2026-08-11)
- **v0.10.3.1** (2026-08-10) — Closes the rest of the audit: a listen you paused your way through counts once rather than not at all, both doors that created duplicate tracks are shut behind one shared definition of "same recording", retired identity history can no longer be deleted out from under its own log, and an unopenable log file stops taking the site down. [changelog](../../CHANGELOG.md#01031--2026-08-10)
- **v0.10.3** (2026-08-10) — Your listening history audited against itself and holding up: normalization re-derived exactly across 132,199 plays, zero dropped observations. Nine defects found at the edges; every ledger row now records *why* it didn't count, Spotify's live API stops stamping the wrong end of a play, the export's own duplicate rows stop double-counting, and a remaster stops splitting into a second track. [changelog](../../CHANGELOG.md#0103--2026-08-10)
- **v0.10.2.14** (2026-08-09) — Fixes the outage the previous release surfaced: a flat environment variable was rebuilding its whole config group and discarding the nested settings around it, which sent the log file to a directory the app can't write and killed startup. [changelog](../../CHANGELOG.md#010214--2026-08-09)
- **v0.10.2.13** (2026-08-09) — Check back on a running export and it tells you where it is: one live view of the whole drain, counted in files and never sliding backwards, with each file's plays and duration kept on its row, waiting files showing when their turn comes, and a failure that stays legible without turning the whole export red. [changelog](../../CHANGELOG.md#010213--2026-08-09)
- **v0.10.2.12** (2026-08-09) — Relinked Spotify ids resolve onto the track your library already holds, so the imports stop failing on your most-played music. The 55 "dead ids" weren't dead: 40 of 47 were relinks, and reuse only checked the ISRC — which a remaster never shares with its original. Failed writes now say so instead of passing for dead identifiers, four dropped counters reach the run record, and an exported `DATABASE_URL` finally beats `.env.local`. [changelog](../../CHANGELOG.md#010212--2026-08-09)
- **v0.10.2.11** (2026-08-09) — Every import chunk now logs what it actually cost (round trips, per-phase timings, per-operation breakdown), the canonical-reuse lookup stops scaling with the whole library, and three round trips per chunk are gone. Measured the database round trip at 24.5ms and proved it a floor: Fly retired its Pacific Northwest region, so statement count is the only remaining lever. [changelog](../../CHANGELOG.md#010211--2026-08-09)
- **v0.10.2.6–2.10** (2026-08-08) — One deploy finishing the import-hardening train: imported tracks belong to the importing user (the tenancy bug behind both a 78-minute import and invisible history — fixed, repaired, and regression-pinned), hand mixd the whole GDPR export and walk away (server-side queue, per-file records), the full Last.fm import drops from a measured 4–6h to under one (batch-first path, 7-day windows), and unattended runs are safe (startup liveness reaper, pre-deploy busy gate). [changelog](../../CHANGELOG.md#01029--2026-08-08)
- **v0.10.2.5** (2026-08-08) — A long import survives a deploy, a restart, or the machine going away, and a killed run reports itself as failed instead of silently "complete" — the autostop incident that stranded 15,317 plays, closed across infra, cancellation, durability and the UI. Rides along: one way to fetch a track (dead-code gate green again) and a dependency-freshness sweep. [changelog](../../CHANGELOG.md#01025--2026-08-08)
- **v0.10.2.4** (2026-08-08) — Import throughput: batched Spotify lookups (~46k requests → ~920) and per-chunk bulk track creation (measured: ~50s of chunk DB time → under a second) put the remaining GDPR files at minutes each; plus the Last.fm checkpoint-integrity fix required before the full-history import, and projection progress/scoping fixes. [changelog](../../CHANGELOG.md#01024--2026-08-08)
- **v0.10.2.3** (2026-08-08) — Dead-ID rescue fixed (quoted search filters — the incident track is now the #1 result), partial-failure runs get an amber "Completed with issues" badge, and Import History lists exactly which tracks couldn't resolve. [changelog](../../CHANGELOG.md#01023--2026-08-08)
- **v0.10.2.2** (2026-08-02) — Import failures surface their reason and one bad track no longer kills the batch: resolver item loops get savepoint isolation (the `InFailedSqlTransaction` cascade that killed the first at-scale GDPR upload), the Import History row records the failure message, connector retries honor a 429's `Retry-After`, and import logs stop claiming success on soft failures. [changelog](../../CHANGELOG.md#01022--2026-08-02)
- **v0.10.2.1** (2026-07-31) — Post-ship review remediation + layer-contract closure: a re-match can no longer depose a pinned primary, the event log agrees with the rows it explains, the agent can list rejected pairs, and `lint-imports` guards the architecture in CI (2026-07-02 dependency audit closed). [changelog](../../CHANGELOG.md#01021--2026-07-31)
- **v0.10.2** (2026-07-31) — Mapping supersession & resolution event log: identity mappings are append-only, so a re-import supersedes rather than overwrites and every accept/reject/merge leaves an auditable event — plus a rejection you can take back (`mixd tracks unreject`, and the assistant). [changelog](../../CHANGELOG.md#0102--2026-07-31)
- **v0.10.1** (2026-07-27) — Continuous play polling: Spotify's recently-played API is polled on an adaptive cadence and refreshed on demand whenever plays are read, so today's listening counts today — plus workflow surfaces that stop lying about their own state. [changelog](../../CHANGELOG.md#0101--2026-07-27)
- **v0.10.0** (2026-07-17) — Convergent play history: canonical plays are a deterministic projection of an immutable observation ledger — re-imports and import order can't change your history, each play keeps the richest field values any source offered, and `mixd plays rebuild [--dry-run]` re-derives the whole history on demand. [changelog](../../CHANGELOG.md#0100--2026-07-17)
- **v0.9.5** (2026-07-16) — Remote MCP server: the same read + confirmable-write tools reachable over authenticated HTTPS at `https://mixd.me/mcp` — point Claude Code, Cursor, or Claude Desktop at your hosted account from any machine and authorize it once in the browser. An in-app OAuth 2.1 authorization server (CIMD + DCR, session-gated consent, rotating refresh tokens), a resource-server-authed stateless `/mcp` transport, and a Postgres-backed pending-action store so two-phase confirmation survives a multi-machine deploy. Local stdio MCP unchanged; the whole surface is off unless a signing key is configured. [changelog](../../CHANGELOG.md#095--2026-07-16)
- **v0.9.4** (2026-07-16) — Follow-ups & hardening: a full-series review of v0.9.0–v0.9.3 with fixes applied — the chat panel can no longer hang after a dropped connection, Stop click, or message cap; write confirmations report real success/failure; chat-launched long operations show progress again; two prompt-injection gaps (subagent summary, operation-failure text) are wrapped; live key validation is rate-limited; several 500-paths are closed; the MCP server survives a read-only spawn dir. Plus the ready-now follow-ups: page-contextual tool routing reclaims hot-slot budget off the workflows page (validated hint map, two-tier cache), and §6.5 of the user flows is rewritten to the shipped assistant. [changelog](../../CHANGELOG.md#094--2026-07-16)
- **v0.9.3** (2026-07-12) — MCP server: point any MCP client (Claude Desktop, Cursor, Claude Code) at your mixd library and drive it with the same read + confirmable-write tools the in-app assistant uses — a local stdio server over the parity registry, installed with `mixd mcp install`, with two-phase mutation confirmation carried in-band. Long-running ops (imports, runs, syncs) stay chat-only pending the post-2026-07-28 Tasks extension.
- **v0.9.2** (2026-07-12) — Agentic depth: the assistant now composes batch library operations in a server-side Python sandbox (only the answer re-enters the conversation), delegates deep investigations to a read-only research subagent that returns one dense summary, and reaches the 34-tool registry through BM25 tool search — with a curated hot set that follows the UI section you're on so the cached prompt prefix stays page-invariant.
- **v0.9.1** (2026-07-11) — Full capability parity: the in-app assistant's shared registry grew to 31 tools covering every read and mutation a user can perform, with two-phase confirmation on writes, long-running imports/syncs/runs streaming progress into chat, and agent-initiated operations attributed in the run log. The parity contract is CI-enforced (`NOT_YET_COVERED` empty) with a generated capability matrix.
- **v0.9.0.1** (2026-07-11) — Per-user, opt-in AI assistant: each user brings their own Anthropic key (validated live, stored encrypted, write-only), and the whole chat surface stays hidden until they connect one — no shared key, no broken affordance.
- **v0.9.0** (2026-07-11) — Workflow Assistant: a persistent right-panel chat turns a plain-English request ("build me a chill weekend playlist") into a real, editable WorkflowDef previewed in the graph renderer and saved on approval — on a parity-classified tool registry the later v0.9.x milestones and the MCP server all consume.

## Shipped — previous cycle (v0.8.x)

- **v0.8.18.3** (2026-07-10) — Neon CI branch-leak fix: push-to-main runs delete their database branch and every CI branch carries a TTL, ending the orphan pile-up that maxed the Neon monthly limit (40 stale branches purged).
- **v0.8.18.2** (2026-07-09) — Dependency freshness sweep: backend + frontend deps to latest (uvicorn, the UI stack, TypeScript 7), an orval regen that fixes `tag` query-param serialization; `better-auth`'s alerts remain blocked on the beta Neon SDK.
- **v0.8.18.1** (2026-07-04) — Identity-review hardening: migration 035 renames stop aborting on collisions, Last.fm's untrusted MBIDs can no longer merge distinct recordings, per-user reviews route to the right owner, and display/promotion agree on equal-confidence ties.
- **v0.8.18** (2026-07-03) — Identity Integrity: the matching layer stops corrupting its own confidence data — freshness-not-confidence re-imports, ISRC-reuse routes to review instead of clobbering, one Last.fm identity per track (migration 035), and drift metrics in `stats --matching`.
- **v0.8.17.2** (2026-07-02) — CI flake fixed: CLI tests pin terminal size, so a green pipeline means green.
- **v0.8.17.1** (2026-07-02) — version metadata corrected after a mistagged ship; deployed code unchanged.
- **v0.8.17** (2026-07-02) — sweep closeout: ratchet re-census, noqa whodunit, visual-gate revival, dependency audit (W1–W10), identity-resolution research + the PDR system.
- **v0.8.16** (2026-07-02) — Sweep Wave 4: executor flatten (characterization tests first) + dead connector-reflection deletion.
- **v0.8.15** (2026-07-02) — Sweep Wave 3: consistent loading/error/empty states (`QueryStates`), track-search de-fork, 13 page decompositions.
- **v0.8.14** (2026-07-02) — Sweep Wave 2: fourteen behavior-preserving backend-structure spokes + a dependency refresh.
- **v0.8.13** (2026-07-02) — Sweep Wave 1: dead code purged, type floor flipped to error, severity tokens (+ a latent dialog-styling fix).
- **v0.8.12** (2026-07-01) — the Fable Sweep audit: working hub + 26 work orders (docs-only, no deploy artifact).
- **v0.8.11** (2026-06-30) — manual playlist track editing: add/remove/reorder from the detail page, with undo.
- **v0.8.10** (2026-06-29) — predictable editor entry, browse-to-link, config-aware validation, day-window rename (migration 033).
- **v0.8.9** (2026-06-28) — workflow templates & import/export.
- **v0.8.7–v0.8.8** (2026-06-25) — import/sync reconciliation: honest diffs, unresolved rows, confirm-token destructive gate, retry-failed-only web surface.
- **v0.8.6** (2026-06-18) — cycle hardening: honest partial-push reporting, unmatched-track surfacing, ORM eager-load guard.
- **v0.8.5** (2026-06-16) — operation & surface reliability: SSE-seam inversion, stranded-plays data-loss fix, server-safe tokens.
- **v0.8.4** (2026-06-09) — background sync scheduling + proactive failure banners.
- **v0.8.3** (2026-06-07) — scheduling web UI + workflow-page redesign with live-run reconnection.
- **v0.8.2** (2026-06-07) — scheduling engine & CLI: daily/weekly, DST-correct, multi-instance leader election.
- **v0.8.1** (2026-05-31) — workflow engine swap: Prefect → stdlib-asyncio DAG executor.
- **v0.8.0** (2026-05-30) — run reliability & validation hardening: crashed-vs-failed statuses, heartbeat watchdog.
- **v0.7.8.20** (2026-05-30) — workflow template kind eliminated → file-backed gallery + clone-on-use.

→ [Completed milestones](completed/) | [Unscheduled ideas](unscheduled.md)

---

## Planned Versions

Each milestone delivers a **vertical slice** — backend API + frontend page together — so every increment is testable end-to-end.

| Version | Goal | Status | Details |
|---------|------|--------|---------|
| **v0.2.7** | Advanced workflow features + DRY consolidation | ✅ Completed | [details](completed/v0.2.x.md#v027-advanced-workflow-features) |
| **v0.3.0** | Web UI foundation + playlists + settings | ✅ Completed | [details](completed/v0.3.x.md#v030-web-ui-foundation--playlists-vertical-slice-1) |
| **v0.3.1** | Imports + real-time progress | ✅ Completed | [details](completed/v0.3.x.md#v031-imports--real-time-progress-vertical-slice-2) |
| **v0.3.2** | Track library + search | ✅ Completed | [details](completed/v0.3.x.md#v032-library--search-vertical-slice-3) |
| **v0.3.3** | Dashboard + stats | ✅ Completed | [details](completed/v0.3.x.md#v033-dashboard--stats-vertical-slice-4) |
| **v0.4.0** | Workflows (persistence, visualization, CRUD) | ✅ Completed | [details](completed/v0.4.x.md#v040-workflow-persistence--visualization-vertical-slice-5a) |
| **v0.4.1** | Workflow execution + run history | ✅ Completed | [details](completed/v0.4.x.md#v041-workflow-execution--run-history-vertical-slice-5b) |
| **v0.4.2** | Run-first workflow UX | ✅ Completed | [details](completed/v0.4.x.md#v042-run-first-workflow-ux-vertical-slice-5c) |
| **v0.4.3** | Visual workflow editor + versioning | ✅ Completed | [details](completed/v0.4.x.md#v043-visual-workflow-editor--preview-vertical-slice-5d) |
| **v0.4.4** | Connector playlist linking | ✅ Completed | [details](completed/v0.4.x.md#v044-connector-playlist-linking-vertical-slice-6) |
| **v0.4.5** | Code & test suite hardening | ✅ Completed | [details](completed/v0.4.x.md#v045-code--test-suite-hardening) |
| **v0.4.6** | Track provenance & duplicate merge | ✅ Completed | [details](completed/v0.4.x.md#v046-track-provenance--merge-vertical-slice-7a) |
| **v0.4.7** | Track relink & unlink | ✅ Completed | [details](completed/v0.4.x.md#v047-track-relink--unlink-vertical-slice-7b) |
| **v0.4.8** | Usability & self-explanatory interface pass | ✅ Completed | [details](completed/v0.4.x.md#v048-usability--self-explanatory-interface-pass) |
| **v0.4.9** | Data integrity & quality audit | ✅ Completed | [details](completed/v0.4.x.md#v049-data-integrity--quality-audit) |
| **v0.4.10** | Cross-service play history deduplication | ✅ Completed | [details](completed/v0.4.x.md#v0410-cross-service-play-history-deduplication) |
| **v0.4.11** | CLI unification & polish | ✅ Completed | [details](completed/v0.4.x.md#v0411-cli-unification--polish) |
| **v0.5.0** | CI/CD + environment hardening | ✅ Completed | [details](completed/v0.5.x.md#v050-cicd--environment-hardening) |
| **v0.5.1** | PostgreSQL migration + optimization | ✅ Completed | [details](completed/v0.5.x.md#v051-postgresql-migration) |
| **v0.5.2** | PostgreSQL-native feature adoption | ✅ Completed | [details](completed/v0.5.x.md#v052-postgresql-native-feature-adoption) |
| **v0.5.3** | Containerization & deployment | ✅ Completed | [details](completed/v0.5.x.md#v053-containerization--deployment) |
| **v0.5.4** | OAuth + integrations UX + WCAG AA + light/dark mode + settings persistence | ✅ Completed | [details](completed/v0.5.x.md#v054-oauth--credentials) |
| **v0.5.5** | Parallel execution & performance | ✅ Completed | [details](completed/v0.5.x.md#v055-parallel-execution--performance) |
| **v0.5.6** | Auth gate, automated deploys & startup DX | ✅ Completed | [details](completed/v0.5.x.md#v056-auth-gate-automated-deploys--startup-dx) |
| **v0.5.7** | Security hardening | ✅ Completed | [details](completed/v0.5.x.md#v057-security-hardening) |
| **v0.5.8** | Playlist sync safety guards | ✅ Completed | [details](completed/v0.5.x.md#v058-playlist-sync-safety-guards) |
| **v0.5.9** | Project rename: narada → mixd | ✅ Completed | [details](completed/v0.5.x.md#v059-project-rename--narada--mixd) |
| **v0.5.10** | Polish, documentation & observability | ✅ Completed | [details](completed/v0.5.x.md#v0510-polish-documentation--observability) |
| **v0.6.0** | Multi-user: schema + user identity + UUIDv7 PKs | ✅ Completed | [details](completed/v0.6.x.md#v060-schema--user-identity-foundation) |
| **v0.6.0.post1** | Neon Auth integration fix (SPA auth flow) | ✅ Completed | [details](completed/v0.6.x.md#v060post1-neon-auth-integration-fix) |
| **v0.6.1** | Account management (profile, sign out, delete) | ✅ Completed | [details](completed/v0.6.x.md#v061-account-management) |
| **v0.6.2** | Multi-user: repository + use case scoping | ✅ Completed | [details](completed/v0.6.x.md#v062-repository--use-case-scoping) |
| **v0.6.3** | Multi-user: per-user OAuth | ✅ Completed | [details](completed/v0.6.x.md#v063-per-user-oauth) |
| **v0.6.4** | Multi-user: testing + data purge | ✅ Completed | [details](completed/v0.6.x.md#v064-testing--data-purge) |
| **v0.6.5** | First-class CLI (identity + feature parity) | ✅ Completed | [details](completed/v0.6.x.md#v065-first-class-cli) |
| **v0.6.6** | Data isolation housekeeping | ✅ Completed | [details](completed/v0.6.x.md#v066-data-isolation-housekeeping) |
| **v0.6.7** | OAuth UX fix & connector card settings | ✅ Completed | [details](completed/v0.6.x.md#v067-oauth-ux-fix--connector-card-settings) |
| **v0.6.8** | Resilient imports, UUID cleanup & review persistence | ✅ Completed | [details](completed/v0.6.x.md#v068-resilient-imports--real-time-progress) |
| **v0.6.9** | SSE auth & connection resilience | ✅ Completed | [details](completed/v0.6.x.md#v069-sse-auth--connection-resilience) |
| **v0.6.10** | Neon platform integration & multi-user hardening | ✅ Completed | [details](completed/v0.6.x.md#v0610-neon-platform-integration--multi-user-hardening) |
| **v0.6.11** | Likes sync resilience & Sync page redesign | ✅ Completed | [details](completed/v0.6.x.md#v0611-likes-sync-resilience--sync-page-redesign) |
| **v0.6.12** | Explicit Any cleanup — zero Any codebase | ✅ Completed | [details](completed/v0.6.x.md#v0612-explicit-any-cleanup--zero-any-codebase) |
| **v0.7.0** | Preference system — rate tracks as hmm/nah/yah/star | ✅ Completed | [details](completed/v0.7.0-1.md#v070-preference-system) |
| **v0.7.1** | Preference sync from likes — imported likes become preferences with original dates | ✅ Completed | [details](completed/v0.7.0-1.md#v071-preference-sync-from-likes) |
| **v0.7.2** | Tagging system — categorize tracks by mood, energy, context | ✅ Completed | [details](completed/v0.7.2-3.md#v072-tagging-system) |
| **v0.7.3** | Playlist browser — browse & import Spotify playlists | ✅ Completed | [details](completed/v0.7.2-3.md#v073-playlist-browser) |
| **v0.7.4** | Tag & preference bootstrap — bulk-map playlists to tags/preferences | ✅ Completed | [details](completed/v0.7.4-5.md#v074-tag--preference-bootstrap) |
| **v0.7.5** | Workflow integration & quick filters | ✅ Completed | [details](completed/v0.7.4-5.md#v075-workflow-integration--quick-filters) |
| **v0.7.6** | Tag maintenance & single-playlist Spotify polish — tag mgmt page, force-refresh, route integration tests | ✅ Completed | [details](completed/v0.7.6.md#v076-tag-maintenance--single-playlist-polish) |
| **v0.7.7** | Operation Run Log — persisted import history + post-run toast | ✅ Completed | [details](completed/v0.7.7.md#v077-operation-run-log) |
| **v0.7.8** | Mobile responsiveness + visual regression baseline (Playwright `toHaveScreenshot`) | ✅ Completed | [details](completed/v0.7.8.md#v078-mobile-responsiveness) |
| **v0.8.0** | Run reliability & validation hardening | 🚀 Shipped | [details](v0.8.0-0.8.4.md#v080-run-reliability--validation-hardening) |
| **v0.8.1** | Workflow engine swap (Prefect → stdlib asyncio) | 🚀 Shipped | [details](v0.8.0-0.8.4.md#v081-workflow-engine-swap-prefect-to-stdlib-asyncio) |
| **v0.8.2** | Workflow scheduling — engine & CLI | 🚀 Shipped | [details](v0.8.0-0.8.4.md#v082-workflow-scheduling---engine--cli) |
| **v0.8.3** | Workflow scheduling — web UI & failure alerts | 🚀 Shipped | [details](v0.8.0-0.8.4.md#v083-workflow-scheduling---web-ui--failure-alerts) |
| **v0.8.4** | Background sync scheduling | 🚀 Shipped | [details](v0.8.0-0.8.4.md#v084-background-sync-scheduling) |
| **v0.8.5** | Operation & surface reliability (design-debt review) | 🚀 Shipped | [details](v0.8.5-0.8.6.md#v085-operation--surface-reliability) |
| **v0.8.6** | Cycle hardening & cleanup (design-debt review) | 🚀 Shipped | [details](v0.8.5-0.8.6.md#v086-cycle-hardening--cleanup) |
| **v0.8.7** | Import/sync reconciliation — reliability (backend + CLI) | 🚀 Shipped | [details](v0.8.7-0.8.8.md#v087-importsync-reliability-backend--cli) |
| **v0.8.8** | Import/sync reconciliation — web UI | 🚀 Shipped | [details](v0.8.7-0.8.8.md#v088-importsync-web-ui) |
| **v0.8.9** | Workflow templates & import/export | 🚀 Shipped | [details](v0.8.9-0.8.10.md#v089-workflow-templates--importexport) |
| **v0.8.10** | Editor polish (predictable canvas + playlist browse) + trustworthy play-history config (absorbed the v0.8.9 review follow-ons; sub-flows cut) | 🚀 Shipped | [details](v0.8.9-0.8.10.md#v0810-editor-polish--trustworthy-play-history-config) |
| **v0.8.11** | Manual playlist track editing (design-debt review) | 🚀 Shipped | [details](v0.8.11.md#v0811-manual-playlist-track-editing) |
| **v0.8.12** | The Fable Sweep — audit & work orders (execution → v0.8.13–v0.8.17; docs-only, no deploy artifact) | 🚀 Shipped | [details](v0.8.12.md#v0812-the-fable-sweep--structural-hardening) |
| **v0.8.13** | Sweep Wave 1 — dead code & free wins (+ basedpyright ratchet flip) | 🚀 Shipped | [details](v0.8.13-0.8.17.md#v0813-sweep-wave-1--dead-code--free-wins) |
| **v0.8.14** | Sweep Wave 2 — backend structure (use-case collapse, persistence, play pipeline) | 🚀 Shipped | [details](v0.8.13-0.8.17.md#v0814-sweep-wave-2--backend-structure) |
| **v0.8.15** | Sweep Wave 3 — frontend structure (QueryStates, search de-fork, page splits) | 🚀 Shipped | [details](v0.8.13-0.8.17.md#v0815-sweep-wave-3--frontend-structure) |
| **v0.8.16** | Sweep Wave 4 — high-risk decompositions (executor flatten, connector contract) | 🚀 Shipped | [details](v0.8.13-0.8.17.md#v0816-sweep-wave-4--high-risk-decompositions) |
| **v0.8.17** | Sweep closeout — ratchet, Fable review & dependency audit | 🚀 Shipped | [details](v0.8.13-0.8.17.md#v0817-sweep-closeout--ratchet--review) |
| **v0.8.18** | Identity integrity — confidence repair, ISRC guards, drift metrics (2026-07 research D1; gates v0.12.1 artist identity, v0.11.x Apple Music, v1.1.x–v1.2.x sharing) | 🚀 Shipped | [details](v0.8.18.md#v0818-identity-integrity) |
| **v0.9.0** | Workflow assistant — right-panel agentic chat (couplefins v1.8.x port) + parity-classified tool registry | 🚀 Shipped | [details](v0.9.x.md#v090-workflow-assistant-agentic-foundation) |
| **v0.9.1** | Full capability parity — every read/mutation as a confirmable tool; agent activity visible in the UI | 🚀 Shipped | [details](v0.9.x.md#v091-full-capability-parity-in-app) |
| **v0.9.2** | Agentic depth — programmatic tool calling, research subagent, tool search, context management, page-contextual tool routing | 🚀 Shipped | [details](v0.9.x.md#v092-agentic-depth) |
| **v0.9.3** | MCP server — mixd as a tool surface (stdio, stateless; Tasks for long ops; consumes the registry) | 🚀 Shipped | [details](v0.9.x.md#v093-mcp-server-mixd-as-a-tool-surface) |
| **v0.9.4** | Follow-ups & hardening — v0.9.x full-series review with fixes applied; page-contextual routing refinement; §6.5 user-flows rewrite | 🚀 Shipped | [details](v0.9.x.md#v094-follow-ups--hardening) |
| **v0.9.5** | Remote MCP server — the tool registry over authenticated Streamable-HTTP on the Fly/Neon production deployment (OAuth 2.1 resource server; per-user, from any agent) | 🚀 Shipped | [details](v0.9.x.md#v095-remote-mcp-server-your-production-library-from-any-agent) |
| **v0.10.0** | Convergent play history — order-free, re-import-safe canonical plays projected from the observation ledger; lands before the first at-scale import ([findings](play-import-convergence-findings.md)) | ✅ Completed | [details](v0.10.x.md#v0100-convergent-play-history) |
| **v0.10.1** | Continuous play polling — Spotify recently-played, demand-driven + adaptive; plus workflow feedback: saves visible immediately, run state visible wherever the user is watching, successful-run count in the list | ✅ Completed | [details](v0.10.x.md#v0101-continuous-play-polling) |
| **v0.10.2** | Mapping supersession & resolution event log (pulled forward so v0.11.x connectors are supersession-native) | ✅ Completed | [details](v0.10.x.md#v0102-mapping-supersession--resolution-event-log) |
| **v0.10.3** | Post-import data integrity audit — adversarial verification of the first at-scale prod imports, plus the remediation it found ([findings](v0.10.3-audit-findings.md)) | ✅ Completed | [details](v0.10.x.md#v0103-post-import-data-integrity-audit) |
| **v0.10.4** | Play history surfaces — global play feed with chart navigator, per-track history on Track Detail, Library sort/filter by play count and recency (default: most recently played) | 🚀 Shipped | [details](v0.10.x.md#v0104-play-history-surfaces) |
| **v0.11.0** | Apple Music foundation — connector auth-state fidelity, MusicKit JS bridge auth, client, ISRC-conservative resolution, play channel | 🚀 Shipped | [details](v0.11.x.md#v0110-apple-music-foundation) |
| **v0.11.1** | Discogs foundation — BYO-token client + collection snapshot | 🚀 Shipped | [details](v0.11.x.md#v0111-discogs-foundation) |
| **v0.11.2** | Spotify API currency — invalid_grant re-auth + reconnect UX, quota-429 discrimination, account_id linkage, explicit disconnect semantics | 🚀 Shipped | [details](v0.11.x.md#v0112-spotify-api-currency) |
| **v0.11.3** | Tidal foundation — BYO-app OAuth 2.1/PKCE auth, client, ISRC-conservative resolution, favorites snapshot | 🚀 Shipped | [details](v0.11.x.md#v0113-tidal-foundation) |
| **v0.11.4** | Web cache consistency — tag-driven invalidation (mutation meta + server-named SSE tags), race-safe core, backend-owned enums | 🚀 Shipped | [details](v0.11.x.md#v0114-web-cache-consistency) |
| **v0.11.5** | Connector quality sweep — shared write pipeline/match strategies/status probes, one request pacer, batch-first hot paths, dead-surface removal | 🚀 Shipped | [details](v0.11.x.md#v0115-connector-quality-sweep) |
| **v0.11.6** | Application-layer quality sweep — connector ports over probes, capability-gated resolvers, transforms into domain, writers serialised at the source | 🚀 Shipped | [details](v0.11.x.md#v0116-application-layer-quality-sweep) |
| **v0.11.7** | Interface-layer quality sweep — typed SSE payloads, declarative connect flows and sync-target readiness, one-branch tables, contract fields over frontend guesses | 🚀 Shipped | [details](v0.11.x.md#v0117-interface-layer-quality-sweep) |
| **v0.12.0** | Entity representation spike — artists/albums across six services, real data (docs-only) | 🚀 Shipped | [details](v0.12.x.md#v0120-entity-representation-spike) |
| **v0.12.1** | First-class artists | 🚀 Shipped | [details](v0.12.x.md#v0121-first-class-artists) |
| **v0.12.2** | First-class albums | 🚀 Shipped | [details](v0.12.x.md#v0122-first-class-albums) |
| **v0.13.0** | Sign-in and shared seams — Sign in with Apple; one name, credential rule, sync, import and likes port for every service | 🚀 Shipped | [details](v0.13.x.md#v0130-sign-in-and-shared-seams) |
| **v0.13.1** | Apple Music likes — hearts both ways; plays that found no song retried; Apple plays polled while you listen | 🚀 Shipped | [details](v0.13.x.md#v0131-apple-music-likes) |
| **v0.13.2** | Apple Music playlists and albums — read, create and append; albums joined by barcode | 🚀 Shipped | [details](v0.13.x.md#v0132-apple-music-playlists-and-albums) |
| **v0.13.3** | Now Playing — see, steer, tag and rate what Spotify plays | 🚀 Shipped | [details](v0.13.x.md#v0133-now-playing) |
| **v0.13.4** | One rating that services feed and follow, playlist rules, a new track page, and Apple Music links | 🚀 Shipped | [details](v0.13.x.md#v0134-one-rating-playlist-rules-and-apple-music-links) |
| **v0.13.5** | The record collection — Discogs records on the albums they are pressings of | 🔜 Not Started | [details](v0.13.x.md#v0135-the-record-collection) |
| **v0.13.6** | Manual listens — log a record, send it to Last.fm, take it back | 🔜 Not Started | [details](v0.13.x.md#v0136-manual-listens) |
| **v0.13.7** | Tidal likes and playlists, with real edits (no plays: Tidal reports none) | 🔜 Not Started | [details](v0.13.x.md#v0137-tidal-likes-and-playlists) |
| **v0.14.0** | Data quality tools | 🔜 Not Started | [details](v0.14.x.md#v0140-data-quality) |
| **v0.14.1** | Rekordbox connector + audio quality enrichment | 🔜 Not Started | [details](v0.14.x.md#v0141-rekordbox-connector) |
| **v0.15.0** | Data sovereignty — continuous archive & exit rights (direction-neutral under PDR-001) | 🔜 Not Started | [details](v0.15.x.md#v0150-data-sovereignty--archive--exit-rights) |
| **v0.15.1** | Onboarding & multi-user hardening | 🔜 Not Started | [details](v0.15.x.md#v0151-onboarding--multi-user-hardening) |
| **v1.0.0** | The gate — maturity review, doors open to invited testers (no new features) | 🔜 Not Started | [details](v1.0.x.md#v100-maturity-gate) |
| **v1.1.0** | Cross-user track identity (social opener; trust machinery parked per 2026-07 revision) | 🔜 Not Started | [details](v1.1.x.md#v110-cross-user-track-identity) |
| **v1.1.1** | Privacy controls & public profiles | 🔜 Not Started | [details](v1.1.x.md#v111-privacy-controls--public-profiles) |
| **v1.1.2** | Social graph & follows | 🔜 Not Started | [details](v1.1.x.md#v112-social-graph--follows) |
| **v1.1.3** | Activity feed & social context | 🔜 Not Started | [details](v1.1.x.md#v113-activity-feed--social-context) |
| **v1.1.4** | Sharing & growth | 🔜 Not Started | [details](v1.1.x.md#v114-sharing--growth) |
| **v1.2.0** | Public track share links + service picker | 🔜 Not Started | [details](v1.2.x.md#v120-public-track-share-links) |
| **v1.2.1** | Saved service preference (cookie + account) | 🔜 Not Started | [details](v1.2.x.md#v121-saved-service-preference) |

---

## Persona Alignment

All three personas use most of what we build. The question isn't "who is this for?" — it's "how does each persona experience this, and are we meeting their needs?" Design every feature assuming all three will interact with it.

See [docs/personas.md](../personas.md) for full persona definitions.

| Version | What | Curator perspective | Tinkerer perspective | Casual perspective |
|---------|------|--------------------|--------------------|-------------------|
| v0.4.x | Workflows | Weekly ritual — build, run, review | Learns system by exploring editor | Not yet reachable (needs LLM, v0.9) |
| v0.5.0–v0.5.3 | Infrastructure | Wants it deployed so they can access from any device | Self-hosts, expects clean setup | Needs hosted instance to exist |
| v0.5.4 | OAuth + auth UX + WCAG + theming + settings | Connects services, picks light/dark mode, settings persist across devices | May prefer CLI auth, but web flow should be clean; appreciates system theme respect | "Connect Spotify" button IS the first impression; light mode widens appeal |
| v0.5.5 | Performance | Faster workflow execution, snappier pages | Appreciates efficient infrastructure | Expects modern web app responsiveness |
| v0.6.x | Multi-user data isolation + first-class CLI | Per-user data isolation, CLI for power curation | Security hardening, CLI as primary interface | Account creation on hosted instance |
| v0.7.x | Preferences + tags + playlist bootstrap | Replaces 4 Spotify playlists with hmm/nah/yah/star, bulk-imports hundreds of themed playlists as tags | Explores tag system, builds taxonomies, workflow nodes for preferences/tags | Likes/dislikes via simple toggle, quick filters for "what should I listen to?" |
| v0.7.8 | Mobile responsiveness | Phone for status checks ("did the overnight sync work?"), laptop for deep curation and workflow editing | Self-host UX feels polished on any viewport; workflow editor stays desktop-only by design | Phone is the primary device — full feature parity except editor; bottom nav, sheet dialogs, no horizontal scroll |
| v0.8.x | Scheduling + templates | Automates the weekly ritual | Templates as onboarding entry point | Scheduling means playlists stay fresh without effort |
| v0.9.x | Agentic workspace — in-app assistant + MCP surface | Delegates the Sunday ritual sentence by sentence — batch maintenance, analysis, imports with live progress | The parity contract is the draw: anything the app can do, their agents (in-app or via MCP from Claude Desktop/Cursor) can do | THE adoption enabler — natural-language workflows change who can use mixd; everyday actions without learning the UI |
| v0.10.x | Play history & mapping integrity | Play counts finally trustworthy and live (poll + export + Last.fm converge) | Observation ledger, rebuild command, append-only mapping history to script against | History "just works" no matter what they connect or re-import |
| v0.11.x | Connector foundations (Apple, Discogs, Tidal) + Spotify currency | Apple listening joins the canonical history; the Discogs and Tidal on-ramps; a Spotify connection that asks to reconnect instead of failing silently | Three new connector auth models to inspect; the shared substrate (token shapes, re-auth states) widened in the open | Groundwork for "connect Apple Music" and "connect Tidal" being first-class buttons |
| v0.12.x | First-class artists & albums | Favorites and artist-driven playlists on identity measured across six services | Entity design in the open (spike findings doc); rich relational model | Browse-by-artist/album navigation every music app is expected to have |
| v0.13.x | Completing the collection | A like counts on every service, records and the plays on them are in the history, and a song is tagged while it plays | One package per service, one contract suite to script and extend against; `mixd listen log`, `mixd collection list` | Apple Music likes and playlists beside Spotify's; a bar that shows what is playing |
| v0.14.x | Data quality + Rekordbox | Fixes mappings, finds gaps, trusts automated results | Rekordbox: purchased music + BPM/key/lossless workflow filters | Fewer wrong-song moments |
| v0.15.x | Sovereignty & gate readiness | Disaster insurance for years of curation | Data sovereignty made tangible | Ownership without self-hosting |
| v1.0.x | The gate | Confidence the data model is stable before guests arrive | An instance they can invite friends to | They can finally get an account |
| v1.1.x | Social layer | Share curated playlists, discover curators | Public API surface, federation potential | Shareable links, follows — the growth mechanism |
| v1.2.x | Track share links | Shares individual track finds with friends; service preference syncs across devices | Public track URL surface, opt-in cookie/DB preference layering | Friend's track link is the entry point — picker page is first contact with mixd |

---

## Infrastructure Readiness Matrix

Visual guide to infrastructure capabilities across version milestones:

| Capability | v0.2.7 (CLI) | v0.3.0 (Web Local) | v0.5.x (Deployed) | v0.6.x (Multi-User) |
|------------|--------------|-------------------|-------------------|---------------------|
| **Testing** | ✅ pytest suite, <1min | ✅ + Vitest components | ✅ + E2E (Playwright) | ✅ + isolation tests |
| **CI/CD** | ⚠️ Manual | ⚠️ Manual | ✅ GitHub Actions | ✅ Same |
| **Deployment** | ✅ uv install | ✅ Local (SQLite) | ✅ Docker + Fly.io | ✅ Same |
| **Observability** | ✅ structlog flat JSON | ✅ Same | ✅ + Fly.io stdout JSON | ✅ Same |
| **Authentication** | ❌ Not needed | ❌ Env var tokens | ✅ Neon Auth + OAuth | ✅ + per-user OAuth |
| **Database** | ✅ SQLite | ✅ PostgreSQL (Docker) | ✅ PostgreSQL | ✅ + user_id scoping |
| **Caching** | ❌ Not needed | ✅ Tanstack Query | ✅ + lru_cache | ✅ Same |
| **Security** | ✅ Env vars, secrets | ✅ + CORS (localhost) | ✅ + HTTPS + JWT | ✅ + token encryption |

**Legend**: ✅ Ready | ⚠️ Needs work | ❌ Not needed

**Note**: Right-sized for a local music community (dozens to low hundreds of users). No Redis, CDN, MFA, load testing, or enterprise observability. Focus on quality code over production infrastructure. Revisit scaling if usage exceeds 100+ active users.

---

## Technology Decision Records

Key architecture & tech choices (see CLAUDE.md for migration details):

- **Current Python & attrs**: Modern type syntax (`str | None`, `class Foo[T]`), immutable domain entities with slots
- **PostgreSQL (v0.5.1)**: Migrated from SQLite for remote hosting and parallel Prefect execution. `psycopg3` driver (SQLAlchemy 2.1 default), managed hosting via Neon (free tier). SQLite removed entirely — PostgreSQL-only. Repository pattern meant zero application-layer code changes. Post-migration optimization: all JSON→JSONB, pg_trgm trigram search, BRIN indexes, DB-side aggregations, tuple IN queries.
- **Vite 8 / Vitest**: Rolldown-powered unified bundler, 10-30x faster builds, native ESM + TypeScript
- **Tailwind CSS v4**: Rust engine (10x performance), @theme design tokens
- **Pydantic v2**: 5-50x faster validation, `from_attributes=True`
- **Clean Architecture + DDD**: Composable workflows, isolated APIs, testable logic (see docs/architecture/README.md)
- **Changelog**: Changelog mode: `release-per-ship`. Versioning: four-segment `major.minor.feature.revision` (`.claude/rules/version-management.md`). Every ship writes a dated `CHANGELOG.md` entry, bumps the `pyproject.toml` version, and tags `vX.Y.Z[.R]` in one session; there is no `[Unreleased]` section. Dated entries start at v0.7.8.20. Earlier releases (v0.2.7–v0.7.8.19) appear in `CHANGELOG.md` only as one-line summaries; their full history lives in the archived series files in [completed/](completed/).

---

## Reference

### Effort Estimates

Never estimate time, always estimate based on relative effort.

| Size    | Complexity Factors           | Criteria                                                                       |
| ------- | ---------------------------- | ------------------------------------------------------------------------------ |
| **XS**  | Well known, isolated         | Minimal unknowns, fits existing components, no dependencies                    |
| **S**   | A little integration         | Simple feature, 1-2 areas touched, low risk, clear requirements                |
| **M**   | Cross-module feature         | 3-4 areas involved, small unknowns, minor dependencies                         |
| **L**   | Architectural impact         | >=3 subsystems, integrations, external APIs, moderate unknowns                  |
| **XL**  | High unknowns & coordination | Cross-team, backend + frontend + infra, regulatory/security concerns           |
| **XXL** | High risk & exploration      | New platform, performance/security domains, prototype-first, many dependencies |

### Status Options
- Not Started
- In Progress
- Blocked
- Completed
