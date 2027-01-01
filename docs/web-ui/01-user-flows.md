# User Flows

> Primary specification document. Every feature decision starts here.
> Technical details (API, components, architecture) flow from these journeys.

Each flow is organized by **user goal**, not by page. Every flow includes:
- **Trigger** -- what prompts the user to start this journey
- **Steps** -- what the user sees and does, step by step
- **Backend calls** -- which API endpoints and use cases are involved
- **Edge cases** -- what can go wrong and how we handle it

> **Status tokens** (re-trued 2026-06-17 against `web/openapi.json`): **✅ Implemented (vX)** = the endpoint is live in the API; **Needs implementation** = the use case may exist but no REST endpoint is wired yet. (The former bare **"Exists"** token was ambiguous — it meant "the use case exists, endpoint unwired" — and has been resolved into one of the two real states throughout this pass.)

## Personas

These flows are primarily designed for **The Weekly Curator** (primary persona). Flows specifically serving **The Tinkerer** (secondary) are noted inline. See [personas.md](../personas.md) for full definitions and anti-personas.

---

## 1. Connecting Services

> **Staged approach**: In v0.3.0–v0.4.0 (local development), connectors use CLI-established credentials read from the local filesystem and environment. In v0.5.0 (deployed), full web OAuth flows replace manual credential management. Both stages share the same Settings page UI — only the auth mechanism behind **Connect** changes.

### 1.1 Connect Spotify

**Trigger**: User navigates to Settings to connect a music service.

#### v0.3.0–v0.4.0: Local credential detection

The web UI reads existing credentials established by the CLI (`mixd` commands or direct env var configuration).

**Steps**:

1. Settings page (`/settings`) shows available connectors with connection status.

2. **Spotify** checks for a valid token in the `.spotify_cache` file (same file the CLI writes).
   - If found and not expired: shows **Connected** with the account name.
   - If expired: backend attempts a token refresh using the stored refresh token.
   - If missing or refresh fails: shows **Not Connected** with guidance: "Run `mixd connectors auth spotify` from the CLI to authenticate, or paste credentials below."

3. **Manual token input** (fallback): Settings provides a text field to paste a Spotify OAuth token directly. This is for development convenience — the CLI remains the primary auth method.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Check status | `GET /connectors` | Read `.spotify_cache` + validate | ✅ Implemented (v0.3.0) |
| Manual input | `POST /connectors/spotify/token` | Store token to `.spotify_cache` | Needs implementation |

**Edge cases**:
- Token expired and refresh fails: show **Disconnected** with re-auth guidance.
- `.spotify_cache` file doesn't exist: show **Not Connected** with CLI instructions.
- User is already connected: "Connect Spotify" button becomes "Reconnect Spotify" (for re-auth via CLI).

#### v0.5.0: Web OAuth flow

With `DatabaseTokenStorage` and a hosted callback URL, the Settings page handles the full OAuth redirect.

**Steps**:

1. Settings page (`/settings`) shows available connectors. Each has a **Connect** button (or **Reconnect** if previously connected).

2. User clicks **Connect Spotify**.
   - Frontend calls `GET /connectors/spotify/auth-url`.
   - Browser redirects to Spotify's OAuth consent page.

3. User grants permission on Spotify.
   - Spotify redirects to `GET /auth/spotify/callback?code=...&state=...`.
   - Backend exchanges code for tokens, stores them in `oauth_tokens` table via `DatabaseTokenStorage`.
   - Browser redirects to `/settings` with a success toast: "Spotify connected."

4. Settings page now shows Spotify as **Connected** with the account name.

**Backend calls**:
| Step | Endpoint | Use Case | Status |
|------|----------|----------|--------|
| 2 | `GET /connectors/{service}/auth-url` | Generate OAuth URL | ✅ Implemented (v0.5.x) |
| 3 | `GET /auth/spotify/callback` | Exchange code, store via `DatabaseTokenStorage` | ✅ Implemented (v0.5.x) |
| 4 | `GET /connectors` | List connector status | ✅ Implemented (v0.3.0) |

**Edge cases**:
- User denies OAuth consent: callback receives `error=access_denied`. Redirect to `/settings` with error toast: "Spotify connection cancelled."
- Token exchange fails (network error, expired code): Show error toast with retry link.

---

### 1.2 Connect Last.fm

**Trigger**: User navigates to Settings to connect Last.fm.

#### v0.3.0–v0.4.0: Environment credentials

Last.fm uses API key + username + password from environment variables. The session key is obtained at runtime via `auth.getMobileSession` and cached in memory (not persisted to disk).

**Steps**:

1. Settings page shows Last.fm connection status.

2. **Last.fm** checks for configured credentials (`LASTFM_API_KEY`, `LASTFM_USERNAME`, `LASTFM_PASSWORD` in environment).
   - If all present: backend calls `auth.getMobileSession` to validate. Shows **Connected** with the username.
   - If missing: shows **Not Connected** with guidance: "Set Last.fm credentials in your environment variables."

3. **Manual credential input** (fallback): Settings provides fields for API key, username, and password. Backend validates by attempting `auth.getMobileSession`.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Check status | `GET /connectors` | Validate env credentials | ✅ Implemented (v0.3.0) |
| Manual input | `POST /connectors/lastfm/credentials` | Validate + store credentials | Needs implementation |

**Edge cases**:
- Invalid credentials: `auth.getMobileSession` fails. Show error: "Last.fm authentication failed. Check your credentials."
- API key valid but password wrong: same error (Last.fm doesn't distinguish).

#### v0.5.0: Web auth flow

With database-backed credential storage, Settings handles the Last.fm web auth flow directly.

**Steps**:

1. User clicks **Connect Last.fm** on the Settings page.
   - A modal opens: "Enter your Last.fm username" with a text input.

2. User enters their username and clicks **Authenticate**.
   - Frontend calls the Last.fm auth URL endpoint.
   - Browser redirects to Last.fm's auth page.

3. User grants permission on Last.fm.
   - Last.fm redirects back with a session token.
   - Backend stores the session key in the database.
   - Browser redirects to `/settings` with success toast: "Last.fm connected."

4. Settings shows Last.fm as **Connected** with the username.

**Backend calls**:
| Step | Endpoint | Use Case | Status |
|------|----------|----------|--------|
| 2 | `GET /connectors/{service}/auth-url` | Generate Last.fm auth URL | ✅ Implemented (v0.5.x) |
| 3 | `GET /auth/lastfm/callback` | Store session key in database | ✅ Implemented (v0.5.x) |

**Edge cases**:
- Last.fm auth fails: redirect with error toast.
- Username doesn't match authenticated account: backend validates and warns.

---

### 1.3 Reconnecting a Service

**Trigger**: The user's sign-in to a service has ended. A Spotify sign-in ends 180 days after the user gave it, and a refresh does not extend it. An Apple Music sign-in ends after about six months. A user can also revoke any of them at the service.

**Steps**:

1. The service refuses the sign-in (a background sync, the visit to the cards, any API call).
   - Backend marks the stored sign-in, clears its tokens, and keeps the account's name. A newer sign-in that was stored meanwhile is not touched.

2. The service's card shows the account's name and **Reconnect**, on every visit until the user does it. The Sync page says "Reconnect *service*", and `mixd connectors` shows the same state.

3. User clicks **Reconnect**. This is the standard connect flow (1.1): sign in at the service, land back on `/settings/integrations` with a success toast.

4. The new sign-in is stamped with `extra_data.authorized_at` (Unix timestamp), and every later refresh carries it forward unchanged. In the last 14 days before the end the card says "Reconnect by *date*".

**Backend calls**:
| Step | Endpoint | Use Case | Status |
|------|----------|----------|--------|
| 1–2 | `GET /connectors` | `status: "needs_reauth"`, and `sign_in_ends_at` where the end is known | ✅ Implemented (v0.13.0) |
| 3 | `GET /connectors/spotify/auth-url` → `GET /auth/spotify/callback` | Standard connect flow | ✅ Implemented (v0.5.x) |

**Edge cases**:
- A sync with a dead sign-in answers 409 `CONNECTOR_RECONNECT` and starts nothing.
- A missing permission is not a dead sign-in: the card stays **Connected**, and only the feature that needs the permission asks for it (409 `CONNECTOR_SCOPE_MISSING`). The card says that a permission is missing and offers **Reconnect**, which gives it.
- A refresh that fails for another reason (network error, 500, a refusal of mixd's own app) is not the user's to fix: the card doesn't change.
- In-flight operations fail permanently (no retry loop) with the reconnect message — a dead sign-in cannot succeed on retry.
- Local dev: `SPOTIFY_REDIRECT_URI` must point at the web callback (`http://localhost:5173/auth/spotify/callback`, registered in the Spotify app dashboard; the Vite `/auth` proxy forwards it) — the CLI flow's one-shot `127.0.0.1:8888` listener dead-ends the web Connect button after approval.

---

### 1.4 Disconnecting a Service (v0.11.2)

**Trigger**: User opens a connector card's settings gear and clicks **Disconnect**.

**Steps**:

1. A confirmation dialog states exactly what disconnect does: credentials are removed; imported likes, plays, playlists, and mappings stay; syncing stops until the user reconnects. The CLI's `mixd connectors disconnect <service>` prints the same meaning after it runs.

2. User confirms. Frontend calls `DELETE /connectors/{service}/token`.
   - Backend deletes only the stored credential row. For a service whose plays mixd polls (Spotify, Apple Music), the polling also stops (a poller against a deleted token is harmless but noisy in the run log).
   - No canonical data — likes, plays, playlists, connector mappings — is touched. Deleting the account doesn't remove it either: that deletes only the sign-in ([open story](../backlog/unscheduled.md#data-ownership)).

3. The connector card returns to **Not Connected**; a later **Connect** re-establishes credentials without re-importing anything already in the library.

**Backend calls**:
| Step | Endpoint | Use Case | Status |
|------|----------|----------|--------|
| 2 | `DELETE /connectors/{service}/token` | Delete stored credential | ✅ Implemented (v0.5.x; scope note v0.11.2) |

**Edge cases**:
- Disconnecting a connector that was never connected: the delete is a no-op (204), no error.
- A non-credentialed connector (MusicBrainz, `coming_soon` stubs): disconnect is not offered — there's no credential to remove.
- Track detail pages and playlists that reference the disconnected service keep showing the data mixd already imported.

---

### 1.5 Signing In with Apple (v0.13.0)

> Backlog: [v0.13.0](../backlog/v0.13.x.md#v0130-sign-in-and-shared-seams). The buttons appear once `APPLE_SIGN_IN` is set, after the auth service is set up for Apple. Signing in with an address and a password stays.

**Trigger**: User opens mixd signed out, or opens Settings → Account to link their Apple ID.

**Steps**:

1. Someone with an account signs in as before and clicks **Link Apple** on the Account page. The page then says that Apple is linked.
2. From then on, **Sign in with Apple** on the sign-in page and Face ID open the same library.
3. After signing in, the user lands on the page they asked for.

**Backend calls**: none in mixd. The browser talks to the auth service, and mixd checks the token as it does today.

**Edge cases**:
- The user cancels at Apple: back on the sign-in page, without an error.
- The address has an account that Apple isn't linked to: a message says to sign in with the password first and to link Apple there.
- "Hide My Email", or another address than the account's, while linking: nothing is linked, and a message says how to share the right address.
- The address isn't on the allowlist, as a hidden one never is: a refusal that names the address and says what to do, not an empty library.
- The browser drops the session after a sign-in: the sign-in page says so, and that Safari needs version 26.2.

---

### 1.6 Changing the Address of an Account (v0.13.1.1)

**Trigger**: User opens Settings → Account and clicks **Change address**, for example because their Apple Account has another address than their mixd account.

**Steps**:

1. User types the new address. mixd checks that they may have it, and only then the auth service emails a code to it. The page says where the email comes from, and that it speaks of signing in.
2. User types the code and their password. An account without a password asks for a second code instead, which went to the old address. The page says that other devices will have to sign in again.
3. The page shows the new address as confirmed. The user signs in with it from now on, and stays signed in here. Other devices are signed out, at the latest after 15 minutes, and the page says so if that failed. The library stays, because it hangs on the account and not on the address.

Until step 2 is right, the account keeps the old address.

**Backend calls**: `POST /account/address/check`, then `POST /account/address`. The browser asks the auth service itself for the codes, and to end the other sessions.

**Edge cases**:
- The new address isn't on the allowlist: no code goes out, and a message says to ask the person who runs this mixd.
- The new address already has an account: the page says so only after the right code, so nobody can find out who has an account.
- A wrong code or password: the address stays, and the user tries again. After three wrong codes only a new code works; after five tries in a minute, the user waits.
- The auth service fails or gives an answer that mixd doesn't know: the address stays.
- The connection drops while mixd makes the change: the page reads the session, and shows the change if it was made.
- A link to set a new password that is still in the old mailbox: it no longer works.
- Connected MCP clients keep working.

---

## 2. Browsing the Library

> **Available starting v0.3.2.** Requires `ListTracksUseCase`, `SearchTracksUseCase`, and `GetTrackDetailsUseCase`.

### 2.1 Library

**Trigger**: User clicks **Library** in the sidebar navigation.

**Steps**:

1. Library page loads with a **paginated track table** of the songs in the library.
   - **The library rule**: a song is in the library once the user has played it, liked it, rated it, tagged it, or put it in a playlist. A song without any of these is **not in the library**: most were skipped, or came from a playlist that is gone. Mixd keeps it, and Library, Artists, Albums, the Dashboard and enrichment leave it out. A counted play, a like, a rating, a tag or a playlist brings it back on the next load, and losing the last of them takes it out again.
   - The header says how many songs outside the library the same search and filters find, play filters aside ("40,207 tracks across all services. 16,795 more are not in your library.") and links to that view, when there are any.
   - Default sort (v0.10.4): most recently played first; never-played tracks sort last.
   - Shows: title, artist(s), album, duration, plays, last played (relative, exact datetime in tooltip), connector icons (which services have this track).
   - Pagination: 50 tracks per page with offset controls.

2. **Search**: User types in the search bar at the top.
   - Frontend debounces (300ms), then calls `GET /tracks?q=<search>&limit=50&offset=0`.
   - Results replace the current list. Total count updates.
   - Search matches against title, artist name, and album.

3. **Filtering**: Filter bar below search with dropdowns:
   - **Connector**: All / Spotify / Last.fm / Apple Music / MusicBrainz
   - **Has mappings**: All / Mapped to all connectors / Missing mappings
   - **Play count** (v0.10.4): Any / Never played / Not in library / 10+ / 50+ presets, plus a custom numeric minimum. "Never played" is saved, rated or tagged, but not played. "Not in library" (`?library=out`) shows the songs that are not in the library, and clears every other play filter.
   - **Play recency** (v0.10.4): Any time / Played this week / Played this month / Not played in 2+ years (rediscovery bucket; excludes never-played tracks)
   - Filters are additive (AND logic). Changing a filter resets to page 1.

4. **Sorting**: Click column headers to sort.
   - Sortable columns: Title (A-Z), Artist (A-Z), Duration, Plays, Last Played
   - Click again to reverse. Active sort column shows arrow indicator.
   - The play columns always show their values ("47", "3h ago"), so a play sort is never ordering by an invisible field.

5. **Selection**: Clicking a track's title navigates to the track detail page (`/library/{id}`). The back link returns to the list with its search, filters, sort and page.

6. **Acting on tracks** (v0.12.1.5):
   - **Rating**: Set, change or clear it in the row. An Undo toast restores the previous value; Cmd/Ctrl+Z runs it.
   - **Row menu**: **Edit tags** and **Add to playlist**. Phone cards carry the same menu.
   - **Selected tracks**: **Add tags**, **Set rating** and **Add to playlist** in the selection bar.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Load page | `GET /tracks?limit=50&offset=0` | `ListTracksUseCase` | ✅ Implemented (v0.3.2) |
| Search | `GET /tracks?q=...&limit=50` | `ListTracksUseCase` (merged search+list) | ✅ Implemented (v0.3.2) |
| Filter by connector | `GET /tracks?connector=spotify` | `ListTracksUseCase` (with filter param) | ✅ Implemented (v0.3.2) |
| Sort | `GET /tracks?sort=last_played_desc` | `ListTracksUseCase` (with sort param) | ✅ Implemented (v0.3.2; play sorts v0.10.4) |
| Play filters | `GET /tracks?min_plays=10`, `?never_played=true`, `?played_within=7`, `?not_played_within=730` | `ListTracksUseCase` | ✅ Implemented (v0.10.4) |
| Not in library | `GET /tracks?library=out`; the header's count asks for `limit=1` | `ListTracksUseCase` | ✅ Implemented |
| Rate | `POST /tracks/preferences/batch` | `SetTrackPreferencesUseCase` | ✅ Implemented (v0.12.1.5) |
| Add to playlist | `POST /playlists/{id}/tracks` | `AddPlaylistTracksUseCase` | ✅ Implemented (v0.8.11) |

**Edge cases**:
- Very large libraries (>50,000 tracks): Offset pagination remains functional. Consider adding "jump to page" input for deep navigation.
- Search returns no results: Show "No tracks matching '...' found." with suggestion to clear filters.
- Search finds only songs outside the library: Say how many, with a **Show tracks not in library** button.
- Slow API response: Show skeleton loading state for the table body.

---

### 2.2 Track Detail

**Trigger**: User clicks a track's title in the Library, a playlist, Plays, or an artist's or album's track list.

**Steps**:

1. Track detail page (`/library/{id}`) loads with, in this order:
   - **Header**: cover, title, artists, album, year and duration; the rating (Star, Yah, Hmm, Skip, Nah) with its meaning in words; the tags; and **Listen on**, a link for each streaming service that has the song
   - **Listening**: total plays, last and first played, a bar chart (hidden below 5 plays), the last 5 days with a play, how often and at which service, and **View all plays** → `/library/plays?track_id={id}`
   - **Playlists** that hold the song: 8, then **Show N more**
   - **Matching details**, closed: how each service was matched, ISRC, and the repairs (Flow 2.3)

2. **Actions**: change the rating, add or remove tags, and **Add to playlist**.

3. The back link returns to the page that the user came from: Library, Plays, the playlist, the album or the artist.

**Backend calls**:
| Action | Endpoint | Use Case |
|--------|----------|----------|
| Load detail | `GET /tracks/{id}` | `GetTrackDetailsUseCase` |
| Which services play music | `GET /connectors` | Connector registry |
| Recent plays | `GET /plays?track_id={id}&limit=50` | `ListPlaysUseCase` |
| Play chart | `GET /plays/histogram?track_id={id}&tz=...` | `GetPlaysHistogramUseCase` |
| Rate | `POST /tracks/preferences/batch` | `SetTrackPreferencesUseCase` |
| Add to playlist | `POST /playlists/{id}/tracks` | `AddPlaylistTracksUseCase` |

**Edge cases**:
- Track is not in the library (Flow 2.1): The page opens as any other, with the line "Not in your library: you haven't played, liked, rated, tagged or saved it."
- A match is doubtful: Matching details opens by itself, and a line under the header says why ("Apple Music has this as 'Glass Harbour (Live at Vega)'.") and leads there. **This is right** beside it confirms the match. With several doubtful matches the line says how many, and each is confirmed in its own row. A match is doubtful below 80 %, or when the service's title differs in more than spelling (case, accents, punctuation, "Pt." for "Part"), a guest credit, or words for the same recording ("Remastered", "Album Version", "Single Version", "Original Mix", "Bonus Track"). A match that the user made or confirmed never is.
- Track has no connector mappings: no **Listen on**, and Matching details says "No service has this song".
- Track has no play history: "No plays yet. They show here after the next import."
- Cover, album, year or duration not known: placeholder art for the cover; the others are left out.
- Track was deleted: 404 response. Show "Track not found" with link back to library.

---

### 2.3 Repairing a Match

**Trigger**: User sees the line about a doubtful match, or finds that a song is wrong or in the library twice, and opens **Matching details** on its page.

**Steps**:

1. Each service's record shows the service's own title, which opens the song there, how it was matched and how sure mixd is. Doubtful ones come first.

2. The user confirms a doubtful record or repairs it:
   - **This is right**: the match is confirmed, and the warning goes. There is no Undo.
   - **Move to another song…**: the record belongs to another song in the library. A dialog searches the library, shows the picked song, and **Move** confirms.
   - **Unlink**: the record is a song of its own. A confirmation says that this can't be undone. A record that no other song has becomes a new track, and the toast links to it.
   - **Make primary**: only where one service has several records.
   - **Merge with…**: the song is in the library twice. A dialog finds the other one and shows both; the merge can't be undone.

3. The page refreshes. A record that the user confirmed or moved says "Confirmed by you", and later imports leave it there.

**Backend calls**:
| Step | Endpoint | Use Case | Status |
|------|----------|----------|--------|
| Search the library | `GET /tracks?q=...` | `ListTracksUseCase` | ✅ Implemented |
| Move | `PATCH /tracks/{id}/mappings/{mapping_id}` | `RelinkConnectorTrackUseCase` | ✅ Implemented |
| This is right | `PATCH /tracks/{id}/mappings/{mapping_id}/confirm` | `ConfirmMappingUseCase` | ✅ Implemented |
| Unlink | `DELETE /tracks/{id}/mappings/{mapping_id}` | `UnlinkConnectorTrackUseCase` | ✅ Implemented |
| Make primary | `PATCH /tracks/{id}/mappings/{mapping_id}/primary` | `SetPrimaryMappingUseCase` | ✅ Implemented |
| Merge | `POST /tracks/{id}/merge` | `MergeTracksUseCase` | ✅ Implemented |

---

### 2.4 Play History Feed (v0.10.4)

**Trigger**: User clicks **Library → Plays** in the sidebar (Library is a nav section with children Tracks, Plays, Artists and Albums), or follows "View all plays" from a Track Detail page.

**Steps**:

1. Plays page (`/library/plays`) loads with:
   - **Plays-over-time bar chart** as the date navigator. Bin size (day/week/month) is chosen server-side from the visible span. Clicking a bar narrows the feed to that period and writes `from`/`to` to the URL; a dismissible range chip clears back to all-time.
   - **Play feed**: a virtualized, newest-first list of play events under sticky day headers ("Today" / "Yesterday" / absolute date). Consecutive plays of the same track collapse into one row with a ×N count and time range. Timestamps are relative for today, time-of-day otherwise, with the exact datetime in the tooltip. Each row shows the track title/artist (linking to `/library/{track_id}`) and per-play source badges from `source_services`.

2. **Filters** (URL-driven, shareable): date range (`from`/`to`), `service`, `track_id`. With `track_id` set, the feed shows one track's complete play history — the target of Track Detail's "View all plays" link.

3. **Infinite scroll**: reaching the end of the list fetches the next page via a timestamp cursor, so rows never shift while live polling inserts new plays.

4. Opening the page demand-pulls play freshness (same trigger as Track Detail), so a listen from minutes ago appears without waiting for the background poll.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Load feed / next page | `GET /plays?limit=100&cursor=...` (+ filters) | `ListPlaysUseCase` | ✅ Implemented (v0.10.4) |
| Chart bins | `GET /plays/histogram?tz=...` (+ filters) | `GetPlaysHistogramUseCase` | ✅ Implemented (v0.10.4) |

**Edge cases**:
- No plays at all: empty state "No plays yet. Import listening history or connect a service to start the feed."
- No plays in a selected range: "No plays in this period. Clear the range to see everything."
- A day spanning a DST shift can bin an edge hour differently between chart and headers (server bins in the user's IANA `tz`; accepted, revisit with the tz note in the backlog spec).

---

### 2.5 Now Playing (v0.13.3)

**Trigger**: Spotify plays on any of the user's devices while mixd is open.

**Steps**:

1. A bar at the bottom shows the cover, title, artists and position, with a link to the song on Spotify. It follows a change of song within about 10 seconds.
2. The user pauses, resumes, skips or seeks. The bar shows Spotify's own answer, not a guess.
3. The user rates or tags the song. A song that mixd has never seen joins the library with that first mark. Undo works as in the Library.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Read what plays | `GET /api/v1/now-playing` | `GetNowPlayingUseCase` | ✅ Implemented (v0.13.3) |
| Steer | `POST /api/v1/now-playing/{action}` | `SteerPlaybackUseCase` | ✅ Implemented (v0.13.3) |
| Find the song in the library | `GET /api/v1/now-playing/track` | `FindPlayingTrackUseCase` | ✅ Implemented (v0.13.3) |
| First rating or tag | `POST /api/v1/now-playing/track` | `MarkPlayingSongUseCase` | ✅ Implemented (v0.13.3) |
| Later ratings and tags | existing track routes | existing use cases | ✅ Implemented (v0.7.x) |

**Edge cases**:
- Nothing plays: no bar.
- No active device, or a device that Spotify can't control: the buttons stay in place, disabled, with the reason.
- The Spotify sign-in lacks the new permissions: the bar asks to reconnect. Likes and plays go on syncing.
- Spotify's quota is used up: the bar says so and stops asking until Spotify allows it again.
- A podcast, an advert or a local file is shown without rating and tags.
- A press without an answer isn't sent again. The bar reads what plays and shows that.
- Apple Music and other services aren't shown.

---

## 3. Managing Playlists

### 3.1 Playlist List

**Trigger**: User clicks **Playlists** in the sidebar.

**Steps**:

1. Playlist list page loads showing all canonical playlists.
   - Each row: Playlist name, Track count, Description (truncated), Connector icons (linked services), Last modified date.
   - Search by name (v0.12.1.5); `/` focuses the search box.
   - Sort by: Name (A-Z), Track count, Last modified (default). Search, sort and page live in the URL.

2. **Create Playlist** button in the top-right corner.

3. Clicking a playlist row navigates to `/playlists/{id}`.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Load list | `GET /playlists?limit=50&offset=0` | `ListPlaylistsUseCase` | ✅ Implemented (v0.3.0) |
| Search and sort | `GET /playlists?q=...&sort=name_asc` | `ListPlaylistsUseCase` | ✅ Implemented (v0.12.1.5) |

**Edge cases**:
- User has many playlists (>100): Paginate; search covers every page.

---

### 3.2 Playlist Detail

**Trigger**: User clicks a playlist from the list.

**Steps**:

1. Playlist detail page (`/playlists/{id}`) loads:
   - **Header**: Playlist name, description, track count, total duration, connector links
   - **Tracks**: Ordered table with columns:
     - Position (#), Title, Artist(s), Album, Duration, Added At, Actions (remove button)
   - **Connector Links** summary: "Linked to Spotify: 'My Playlist'" with sync status badge

2. The track table supports:
   - **Reorder** by drag, keyboard or menu (see Flow 3.5)
   - **Remove** individual tracks (see Flow 3.6)
   - **Batch operations**: Multi-select checkbox column. Selected tracks enable "Remove Selected" action.

3. **Action buttons** in the header:
   - **Add Tracks** (see Flow 3.4)
   - **Edit Details**: name and description are edited where they are read (v0.12.1.5). Enter or leaving the field saves, Escape restores, and an emptied description is cleared.
   - **Manage Links** (navigates to `/playlists/{id}/links`)
   - **Delete Playlist** (danger action with confirmation)

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Load detail | `GET /playlists/{id}` | `ReadCanonicalPlaylistUseCase` | ✅ Implemented (v0.3.0) |
| Load tracks | `GET /playlists/{id}/tracks?limit=50&offset=0` | `ReadCanonicalPlaylistUseCase` | ✅ Implemented (v0.3.0) |
| Remove track | `DELETE /playlists/{id}/tracks/{entry_id}` | `UpdateCanonicalPlaylistUseCase` | Needs implementation |
| Reorder | `PATCH /playlists/{id}/tracks/reorder` | `UpdateCanonicalPlaylistUseCase` | Needs implementation |
| Edit details | `PATCH /playlists/{id}` | `UpdateCanonicalPlaylistUseCase` | ✅ Implemented (v0.3.0) |
| Delete | `DELETE /playlists/{id}` | `DeleteCanonicalPlaylistUseCase` | ✅ Implemented (v0.3.0) |

**Edge cases**:
- Very large playlist (>1,000 tracks): Only the rows near the screen are on the page, so moves stay fast, and the browser's find-in-page and printing cover only those. Move to position (Flow 3.5) reaches any place without a long drag.
- Concurrent edit: If another operation (workflow, sync) modifies the playlist while user is viewing, stale data is possible. Tanstack Query's stale-while-revalidate handles this, but destructive operations should re-fetch before applying.

---

### 3.3 Creating a Playlist

**Trigger**: User clicks **Create Playlist** on the playlist list page.

**Steps**:

1. A modal (or inline form) opens:
   - **Name** (required): text input
   - **Description** (optional): textarea
   - **Create** and **Cancel** buttons

2. User fills in details and clicks **Create**.
   - Frontend calls `POST /playlists` with `{ name, description }`.
   - On success: navigates to the new playlist's detail page (`/playlists/{new_id}`).
   - The playlist starts empty. An inline prompt suggests: "Add tracks to get started."

**Backend calls**:
| Step | Endpoint | Use Case | Status |
|------|----------|----------|--------|
| 2 | `POST /playlists` | `CreateCanonicalPlaylistUseCase` | ✅ Implemented (v0.3.0) |

**Edge cases**:
- Duplicate name: Backend allows it (playlists identified by ID, not name). No conflict.
- Empty name: Frontend validation prevents submission. Backend also validates.

---

### 3.4 Adding Tracks to a Playlist

**Trigger**: User clicks **Add Tracks** on a playlist detail page.

**Steps**:

1. A **search modal** opens (full-screen on mobile, large modal on desktop):
   - Search input at top, pre-focused.
   - Results shown as a track list with checkboxes for multi-select.

2. User searches for tracks by title/artist.
   - Frontend calls `GET /tracks?q=...&library=all&limit=20`. The search finds every track, and a result says so when it is not in the library. Adding it brings it into the library. The merge and relink pickers search the same way.
   - Results appear with: checkbox, title, artist, album, duration.
   - Already-in-playlist tracks are visually indicated (greyed checkbox, "Already added" badge).

3. User checks multiple tracks and clicks **Add Selected** (count badge on button: "Add 5 Tracks").
   - Frontend calls `POST /playlists/{id}/tracks` with `{ track_ids: [1, 2, 3, 4, 5] }`.
   - Modal closes. Playlist detail refreshes. Toast: "5 tracks added."

4. Tracks are appended to the end of the playlist by default.

**Backend calls**:
| Step | Endpoint | Use Case | Status |
|------|----------|----------|--------|
| 2 | `GET /tracks?q=...` | `ListTracksUseCase` (merged search+list) | ✅ Implemented (v0.3.2) |
| 3 | `POST /playlists/{id}/tracks` | `AddPlaylistTracksUseCase` | ✅ Implemented (v0.8.11) |

**Edge cases**:
- User tries to add a track that's already in the playlist: Backend allows duplicates (some playlists intentionally repeat tracks; each occurrence is a distinct `PlaylistEntry`). UI shows an "Added" badge but doesn't prevent re-adding. Distinct from workflow append, which dedupes — see `_append_entries`.
- Adding many tracks at once (>50): Batch the request. Show progress if needed.

---

### 3.5 Reordering Tracks

**Trigger**: User wants to change track order in a playlist.

**Steps**:

1. On the playlist detail page, rows carry a drag handle (dnd-kit sortable).
   - **Drag-and-drop**: grab the handle (⠿) on the left of a row and drag to a new position; a lifted row + gap indicate the drop target.
   - **Keyboard accessible**: focus the handle, Space/Enter to lift, Up/Down arrows to move, Space/Enter to drop, Esc to cancel. Live-region announces "Moved {title} to position n of N".

   - **Shortcuts** (v0.12.1.5): Alt+Up / Alt+Down moves the focused row one place; presses within half a second count as one move, and focus follows the row.
   - **Row menu** (v0.12.1.5): Move to top, Move to bottom, Move to position.
   - **Selection** (v0.12.1.5): dragging or moving a selected row moves every selected track together, in their current order.

2. After repositioning, the new order is submitted.
   - Frontend calls `PATCH /playlists/{id}/tracks/reorder` with `{ entry_ids: [...] }` (the full ordered list of entry ids).
   - Optimistic update: UI immediately reflects the new order. Reverts (+ error toast) on failure.
   - **Undo** (v0.12.1.5): the toast, or Cmd/Ctrl+Z, puts the tracks back beside their old neighbour. If the playlist changed in a way that prevents it, the toast says so and the list reloads.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Full reorder | `PATCH /playlists/{id}/tracks/reorder` | `ReorderPlaylistEntriesUseCase` | ✅ Implemented (v0.8.11) |
| Single move | `PATCH /playlists/{id}/tracks/move` | — | Deferred — full-list reorder covers it; revisit only if large-playlist payloads warrant it |

**Edge cases**:
- Reorder fails (network error): Revert to previous order. Toast: "Reorder failed. Your changes were not saved."
- Large playlist reorder: Only send the full entry_ids list, not track data. Keep payload small.

---

### 3.6 Removing Tracks

**Trigger**: User wants to remove tracks from a playlist.

**Steps**:

No confirmation dialog — removal is **optimistic with an Undo snackbar** (the 2026 norm across Spotify/Apple Music/YouTube Music/Tidal; NN/g's "easy reversal over up-front confirmation"). Undo preserves the entry's identity (`added_at`/position) because the `DELETE` is *deferred* until the snackbar's window elapses — an undone removal never reaches the server.

1. **Single track**: Click the **✕** on a track row.
   - The row disappears immediately; a "Removed track — **Undo**" snackbar appears (~7s, keyboard-reachable).
   - On window elapse, frontend calls `DELETE /playlists/{id}/tracks/{entry_id}`. Clicking **Undo** cancels it and restores the row.

2. **Batch removal**: Check multiple tracks, click **Remove selected** in the contextual bar.
   - Rows disappear immediately; one consolidated "Removed N tracks — **Undo**" snackbar.
   - On window elapse, frontend calls `DELETE /playlists/{id}/tracks` with `{ entry_ids: [...] }` (batch endpoint).

3. A pending removal commits immediately if another edit (reorder/add) or navigation preempts it.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Single remove | `DELETE /playlists/{id}/tracks/{entry_id}` | `RemovePlaylistEntriesUseCase` | ✅ Implemented (v0.8.11) |
| Batch remove | `DELETE /playlists/{id}/tracks` (body: entry_ids) | `RemovePlaylistEntriesUseCase` | ✅ Implemented (v0.8.11) |

**Edge cases**:
- Track was already removed (by another operation): 404 on the entry. Toast: "Couldn't remove — tracks restored." Refresh list.

---

## 4. Importing Data & Monitoring Sync

> **Available starting v0.3.1.** Requires `SSEProgressSubscriber` and import API routes. Import use cases already exist.

### 4.1 Import Center

> **⚠ Superseded IA (re-trued 2026-06-17):** the single "Import Center" page described below was rebuilt as two Settings sub-pages — **`/settings/sync`** (operations + checkpoints) and **`/settings/activity`** (every run, Flow 4.6). The endpoint inventory in this section is still accurate; the page layout and the `/imports` route are not.

**Trigger**: User clicks **Imports** in the sidebar.

**Steps**:

1. Import center page (`/imports`) shows:
   - **Available Operations** section:
     - Each card shows: operation name, description, connector icon, last run time, status badge
     - Cards:
       - One card per sync target, from `GET /sync/targets` -- `POST /sync/targets/{target}/run`
       - "Upload Spotify GDPR Export" -- `POST /imports/spotify/history`

   - **Sync Checkpoints** section:
     - Table showing: Service, Entity Type, Last Sync Timestamp, Cursor/Position
     - Helps user understand how far each incremental import has progressed

   - **Recent Operations** section (activity feed):
     - Last 20 operations with: name, status, started_at, duration, summary
     - Click to expand for full result details

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| List checkpoints | `GET /imports/checkpoints` | Checkpoint query | ✅ Implemented (v0.3.1) |

---

### 4.2 Last.fm History Import with Live Progress

**Trigger**: User clicks "Import Last.fm Listening History" card.

**Steps**:

1. A configuration panel slides open (or modal):
   - **Date range** (optional): "From" date picker, "To" date picker
   - Defaults: "From" = last checkpoint date (shown), "To" = today
   - Helper text: "Incremental import -- only new plays since last import will be fetched."
   - **Start Import** button

2. User clicks **Start Import**.
   - Frontend calls `POST /sync/targets/lastfm:plays/run` with `{ mode }`.
   - Returns `{ operation_id: "..." }`.

3. The card transitions to a **live progress view**:
   - Operation title: "Importing Last.fm listening history"
   - Progress bar: indeterminate initially, then determinate once page count is known
   - Stats: "Page 12 of ~47 | 2,340 plays fetched | 1,890 new, 450 duplicates"
   - Live message from SSE: "Fetching page 12... Resolving tracks..."
   - **Cancel** button

4. SSE stream (`GET /operations/{id}/progress`) delivers events:
   ```
   event: progress
   data: {"operation_id":"...","status":"RUNNING","current":2340,"total":9400,"message":"Fetching page 12 of ~47"}
   ```

5. On completion:
   - Summary card: "Import complete. 9,400 plays processed. 8,100 new plays imported. 1,300 duplicates skipped. 15 tracks could not be resolved."
   - Checkpoint updated (shown in Sync Checkpoints section).
   - **View Play History** button → `/library/plays` (Flow 2.4). *Destination exists since v0.10.4; the button itself is not yet rendered by the import completion card.*

**Backend calls**:
| Step | Endpoint | Use Case | Status |
|------|----------|----------|--------|
| 2 | `POST /sync/targets/lastfm:plays/run` | `ImportTracksUseCase` | ✅ Implemented (v0.13.0) |
| 4 | `GET /operations/{id}/progress` | SSE stream | ✅ Implemented (v0.3.1) |
| 5 | `GET /imports/checkpoints` | Checkpoint query | ✅ Implemented (v0.3.1) |

**Edge cases**:
- Last.fm API rate limited (429): Backend handles retries transparently. Progress message shows "Rate limited, waiting..." SSE events continue.
- Import takes very long (>10 min for large histories): Progress continues. Browser tab shows operation name in title. Notification on completion if tab is backgrounded.
- User cancels: graceful halt; already-imported plays are kept, checkpoint updated to last successful page (see Cross-Cutting Concerns: Operation Cancellation).
- Network interruption during import: Backend continues (import runs server-side). Frontend reconnects SSE. On reconnect, catches up via `Last-Event-ID`.

---

### 4.3 Uploading Spotify GDPR Export

**Trigger**: User clicks "Upload Spotify GDPR Export" card.

**Steps**:

1. Upload panel opens:
   - Instructions: "Upload the JSON files from your Spotify data export (Settings > Privacy > Download your data)."
   - **File drop zone**: "Drag and drop files here, or click to browse"
   - Accepts multiple `.json` files simultaneously
   - Shows file list with names and sizes after selection

2. User selects/drops files and clicks **Upload & Import**.
   - Frontend sends `POST /imports/spotify/history` as `multipart/form-data` with all files (single file = one-entry queue).
   - Returns the queue: `{ queue_id, operation_id, started_at, entries: [...] }`. Each entry carries `filename`, `position`, `status`, `size_bytes`, `started_at`/`settled_at`, `counts`, and the `operation_id`/`run_id` that appear once it starts.

3. A server-side queue drains the files one at a time, in order. **The drain is a single operation** — `operation_id` is stable for the whole export, and the client attaches to it once rather than re-attaching per file. Each file streams as a sub-operation of it (`sub_operation_started` → `sub_progress` → `sub_operation_completed` carrying that file's counts). A failed file never stops the queue.

4. The card shows a manifest: overall position counted in **files** (`Importing 4 of 13`, advancing only as a file settles, so it never rewinds), a hedged batch estimate once two files have settled, and a per-file row each. Failed rows pin to the top with their reason; the running row expands to an `Ingest → Resolve → Project` step strip plus its live bar; settled rows collapse to plays and duration; waiting rows show queue position and estimated start. The header stays neutral while draining and becomes a receipt at the end.

5. A reloaded tab re-attaches via the queue endpoint, which carries per-file counts and timings — so the view restores whether or not the stream is still alive. Each file is its own run in Activity. **Cancel remaining** drops not-yet-started entries; the running file finishes.

**Backend calls**:
| Step | Endpoint | Use Case | Status |
|------|----------|----------|--------|
| 2 | `POST /imports/spotify/history` (`files: list`) | queue sequencer → `ImportTracksUseCase` (file variant) per entry | ✅ Implemented (v0.10.2.6) |
| 3 | `GET /operations/{queue operation_id}/progress` | drain SSE stream; files as sub-operations | ✅ Implemented (v0.10.2.13) |
| 4 | `GET /imports/spotify/history/queue` | in-process queue registry; restore source | ✅ Implemented (v0.10.2.6, enriched v0.10.2.13) |
| 5 | `DELETE /imports/spotify/history/queue` | cancel not-yet-started entries | ✅ Implemented (v0.10.2.6) |

**Edge cases**:
- Wrong file format: the file's run records `error` with its reason; the queue continues with the next file.
- Caps: 100MB per file, 500MB / 25 files per queue — enforced on real bytes while streaming; an oversize request rejects before any entry starts.
- Partial file set: user uploads only some history files. Backend processes what's given; re-uploads are zero-delta, so re-queueing anything is safe.
- A second upload while a queue is draining returns `409 QUEUE_ACTIVE`.
- Queue durability is bounded by the machine: uploads sit on ephemeral disk, so a machine restart loses queued-not-started files (finished runs stand in Activity; the user re-uploads the remainder).

---

### 4.4 Export Likes to Last.fm

**Trigger**: User looks at the "Likes to Last.fm" card. Nothing is sent until they start the export or give it a schedule.

**Steps**:

1. The card says what it will do:
   - "Keep your likes on Last.fm in step with your ratings."
   - The choice "Yah and Star" or "Star only", with one line on what it does. Last.fm starts at "Star only".
   - Both counts: "142 likes to send, 4 to take back". A like is taken back only after the user rates the song lower by hand.

2. User clicks **Update likes**.
   - Calls `POST /sync/targets/lastfm:likes_export/run`.
   - Returns `{ operation_id }`. Progress view shows.

3. Progress: "Sending like 101 of 142..."

4. Completion: "Sent 139 likes, took back 4 likes". The run in Activity says that 3 failed, and why. The next export sends those again.

**Backend calls**:
| Step | Endpoint | Use Case | Status |
|------|----------|----------|--------|
| 1 | `GET /imports/checkpoints` (`unsent_count`, `to_take_back_count`) | `GetSyncCheckpointStatusUseCase` | ✅ Implemented (v0.13.0) |
| 2 | `POST /sync/targets/lastfm:likes_export/run` | `ExportLikesUseCase` | ✅ Implemented (v0.13.0) |

**Edge cases**:
- Last.fm rate limiting: Backend retries with exponential backoff. Progress shows "Rate limited, retrying..."
- Track not found on Last.fm: Logged in summary. Non-blocking -- other tracks continue.

---

### 4.5 Sync Checkpoint Visibility

**Trigger**: User wants to understand import state (part of Import Center, Flow 4.1).

**Steps**:

1. Sync Checkpoints table on the Import Center page shows:
   | Service | Type | Last Sync | Status |
   |---------|------|-----------|--------|
   | Last.fm | Play History | 2026-02-28 14:30 UTC | Up to date |
   | Spotify | Liked Songs | 2026-02-15 09:00 UTC | 14 days ago |
   | Spotify | Play History (GDPR) | 2026-01-01 00:00 UTC | File import |

2. Each row has a staleness indicator:
   - **Green** "Up to date": synced within configured freshness threshold
   - **Yellow** "X days ago": approaching staleness
   - **Red** "Stale": exceeds freshness threshold
   - Clicking a stale row navigates to the corresponding Import Center operation card to re-run.

> **⚠ Not yet built (2026-06-17):** configurable green/yellow/red staleness thresholds are aspirational; the checkpoint-list endpoint exists but the freshness-threshold UI does not.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Load checkpoints | `GET /imports/checkpoints` | Checkpoint query | ✅ Implemented (v0.3.1) |

---

### 4.6 Activity

**Trigger**: User clicks **Activity** under Settings, or the "N operations running" badge in the sidebar.

**Steps**:

1. The page (`/settings/activity`) lists every import, sync, playlist operation and workflow run, newest first, whoever started it. Previews leave no record and are not listed, and neither is the lookup of an album or an artist that a page shows.
2. A running operation shows its live progress in its row: count of total, and the current message. The row settles when the run ends. A run that starts elsewhere appears without a reload.
3. Opening a row (`?run=<id>`) shows its counts and the items it couldn't process. A workflow run's row leads to its own run page.
4. **Filter by type** (`?type=`) narrows the list to listening history, likes, playlists, artists or workflows. A scheduled sync is under the work it does.
5. **Load more** adds older runs below.

With one operation running, the badge leads straight to that run.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| List runs | `GET /operation-runs` | `ListOperationRunsUseCase` | ✅ Implemented |
| Open a row | `GET /operation-runs/{run_id}` | `GetOperationRunUseCase` | ✅ Implemented |

---

### 4.7 The Same Likes on Every Service (v0.13.1)

> ✅ Works with Spotify (in since v0.3.1, out since v0.13.4), Last.fm (likes out, Flow 4.4) and Apple Music (both, v0.13.1). 🔜 Planned for Tidal (v0.13.7). Backlog: [v0.13.1](../backlog/v0.13.x.md#v0131-apple-music-likes).

**Trigger**: User opens Settings → Sync with a service connected that can take or give likes.

**Steps**:

1. The page goes from listening history to likes to playlist rules (Flow 4.8). Under Likes, each service has one card: "A like on Apple Music means: Yah / Star", and below it that service's import and sending. The line of each direction follows the choice.
2. "Likes to Apple Music" is off at first. It says how many likes it will send, and that Apple Music adds each of these songs to the user's library. **Update likes** then asks how many to send now, with 100 filled in, and says how many it takes back; 0 only takes likes back. This holds for every service. A sync without a schedule offers "Set a schedule". The first schedule repeats the numbers and the note before it is saved. If the numbers don't load, the card says so and nothing starts.
3. "Likes from Apple Music" brings hearts in. Each gives its song at least the rating that a like on Apple Music means (Yah, until the user chooses Star), and that rating goes on to the other services where a like means no more than that.
4. The result says how many songs can't be sent: the ones that the service doesn't have, and on Apple Music those that Apple says the user dislikes, or refuses for good. It also says how many likes still wait.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| List what can sync | `GET /sync/targets` | Derived from the services' capabilities | ✅ Implemented (v0.13.0) |
| Run one | `POST /sync/targets/{target}/run` | Likes import or export | ✅ Implemented (v0.13.0) |

**Edge cases**:
- A song saved in the Apple library without a heart isn't a like and isn't imported.
- An Apple Music account without a favorites playlist has no hearts. If mixd can't tell which playlist holds them, the import stops and says so.
- Taking a like back on one service changes neither the rating nor the other services. Rating the song lower in mixd takes the like back on each.
- A song the service doesn't have is looked for again later, less often each time.

### 4.8 Playlist Rules (v0.13.4)

**Trigger**: User keeps playlists on a service that mean something, such as "the best ones", and opens Settings → Sync.

**Steps**:

1. **Add a rule** asks for the service, if several have playlists, then for one or more playlists, then for a rating or a tag. The songs already there get it at once, or at the next run if one is running. If no run can start, mixd says to press **Run now**. A song you add becomes a Star, unless you rated it Nah or Skip since.
2. **If a playlist has another rating rule**, the dialog names it, says how many songs still have its rating, and asks: change them too, or keep them. Nothing is chosen beforehand, and the rule can't be saved without a choice. Ratings by hand stay in both cases. If the new rating is lower, the dialog also says that no like is taken back.
3. The section shows a card for each service with rules. A rule stands under what it gives, "Star, 7 playlists, 357 songs so far", with its playlists below. The number counts each song that the rule has handled, also one that has left the playlist. A playlist that is no longer in the account keeps its name.
4. The rules of a service run on a schedule or with **Run now**. A song is handled once, when it appears in the playlist, so a rating or tag that the user changes later stays.
5. **Remove** takes the rule from all of its playlists, or from one, with Undo. The songs keep what they got. Undo brings the same rule back: it still knows which songs it handled, and a song added in between gets its rating at the next run.

The menu of a playlist in the import dialog has "Add a rule…" and "Remove rule" too.

**Backend calls**:
| Action | Endpoint |
|--------|----------|
| List the rules | `GET /playlist-assignments` |
| See which rating rules a new one replaces | `POST /playlist-assignments/preview` |
| Make a rule for several playlists | `POST /playlist-assignments` |
| Remove one | `DELETE /playlist-assignments/{id}` |
| Undo | `POST /playlist-assignments/{id}/restore` |
| Run now | `POST /sync/targets/{service}:playlist_rules/run` |

**Edge cases**:
- A playlist has one rating rule, so a new one takes the place of the old.
- A song that leaves a playlist keeps its rating and tags, also when the playlist is emptied.
- A song that was taken out and added again counts as new where the service says when it was added, as Spotify does. Apple Music doesn't, so there it doesn't.
- Without a date, a Nah or Skip by hand always stands.
- A playlist that is deleted or empty gives no songs, and nobody can tell which. Its rule says so, with the day since when. It is no error of the run.
- A playlist that the account no longer shows stays in the list and says so. Its rule can only be removed, and Undo works there too.

---

## 5. Managing Connector Links

> **Available starting v0.4.4.** Requires connector playlist linking use cases and playlist links API routes.

> **⚠ Sync-direction model re-trued 2026-06-17:** flows 5.1–5.3 describe a three-state model (*Mixd Master / Connector Master / Manual*). The shipped `SyncDirection` enum is **two-value — `PUSH` (canonical → external) and `PULL` (external → canonical)**; there is no separate "Manual" state. Read the badges and radio options below as PUSH/PULL.

### 5.1 Viewing Linked External Playlists

**Trigger**: User clicks **Manage Links** on a playlist detail page, or navigates to `/playlists/{id}/links`.

**Steps**:

1. Links page shows:
   - **Linked Playlists** table:
     | Connector | External Playlist | Sync Direction | Last Synced | Actions |
     |-----------|-----------------|----------------|-------------|---------|
     | Spotify | "My Chill Mix" | Mixd Master | 2 hours ago | Sync / Edit / Unlink |
     | Apple Music | "Chill Vibes" | Manual | Never | Push / Pull / Edit / Unlink |

   - **Link New** button

2. **Sync direction badges** are color-coded:
   - **Mixd Master** (blue): Mixd pushes changes to connector
   - **Connector Master** (green): Connector changes pulled into Mixd
   - **Manual** (grey): User triggers push/pull explicitly

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Load links | `GET /playlists/{id}/links` | Query connector playlist links | ✅ Implemented (v0.4.4) |

---

### 5.2 Linking to an External Playlist

**Trigger**: User clicks **Link New** on the playlist links page.

**Steps**:

1. A modal opens with connector selection:
   - "Link to an external playlist"
   - Connector tabs: Spotify / Apple Music (only connected connectors shown)

2. User selects a connector (e.g., Spotify).

3. **Browse/search picker** appears (improvement over current spec's raw ID input):
   - Two modes:
     - **Browse**: Shows user's Spotify playlists in a scrollable list. Calls `GET /connectors/spotify/playlists`.
     - **Search**: Search Spotify playlists by name. Calls `GET /connectors/spotify/playlists?q=...`.
   - Each result: playlist name, track count, owner, thumbnail

4. User selects a playlist and chooses **sync direction**:
   - Radio buttons: Mixd Master / Connector Master / Manual
   - Helper text explains each option:
     - Mixd Master: "Changes you make in Mixd will be pushed to Spotify."
     - Connector Master: "Changes on Spotify will be pulled into Mixd."
     - Manual: "You control when to push or pull. No automatic sync."

5. User clicks **Link**.
   - Frontend calls `POST /playlists/{id}/links` with `{ connector, connector_playlist_id, sync_direction }`.
   - Success: link appears in the table. Toast: "Linked to Spotify playlist 'My Chill Mix'."

**Backend calls**:
| Step | Endpoint | Use Case | Status |
|------|----------|----------|--------|
| 3 | `GET /connectors/{service}/playlists` | Browse user's playlists | ✅ Implemented |
| 3 | `GET /connectors/{service}/playlists?q=...` | Search playlists (no server-side `q` param yet; filter client-side) | Needs implementation |
| 5 | `POST /playlists/{id}/links` | `CreatePlaylistLinkUseCase` | ✅ Implemented (v0.4.4) |

**Edge cases**:
- Spotify playlist already linked to another canonical playlist: Warning "This Spotify playlist is already linked to 'Other Playlist'. Link anyway?" (creates a second link).
- Connector not connected: Tab is disabled with "Connect Spotify first" message.
- User's Spotify has many playlists (>200): Paginate the browse list.

---

### 5.3 Sync Direction Configuration

**Trigger**: User clicks **Edit** on a connector link row.

**Steps**:

1. Edit modal shows current sync direction with radio buttons.
2. User changes direction and clicks **Save**.
   - Calls `PATCH /playlists/{id}/links/{link_id}` with `{ sync_direction }`.
3. Updated direction reflected in the table.

**A service that can't remove or reorder songs (Apple Music, v0.13.2+)** is offered for **PULL** only, with the line "Apple Music can take new songs, but mixd can't keep a playlist there equal to this one." The API refuses a push there with `422 PLAYLIST_NOT_EDITABLE`, before it asks the service anything. A workflow can still create an Apple playlist or add to one (Flow 6.2), and the link that it makes pulls.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Update direction | `PATCH /playlists/{id}/links/{link_id}` | `UpdatePlaylistLinkUseCase` | ✅ Implemented (v0.4.4) |

---

### 5.4 Manual Push/Pull

**Trigger**: User clicks **Push** or **Pull** on a Manual-direction link, or **Sync** on a Mixd/Connector Master link.

**Steps**:

1. Confirmation dialog:
   - **Push**: "Push Mixd playlist 'X' to Spotify? This will update the Spotify playlist to match."
   - **Pull**: "Pull Spotify playlist 'X' into Mixd? This will update the Mixd playlist to match Spotify."

2. User confirms.
   - Calls `POST /playlists/{id}/links/{link_id}/sync` with `{ direction: "push" | "pull" }`.
   - Returns `{ operation_id }`.

3. Progress view shows sync progress (SSE).
   - "Syncing... Calculating diff... Adding 5 tracks, removing 2, reordering 3..."

4. Completion summary:
   - "Sync complete. 5 tracks added, 2 removed, 3 reordered on Spotify."
   - When some canonical tracks have no match on the destination connector, the
     summary also reports them as **unmatched** (e.g. "+5 added · -2 removed ·
     2 unmatched"), persisted on the link and shown on reload. Hovering explains:
     "No matching track found on the destination — they stay in your Mixd
     playlist." Connector-agnostic wording (not "not on Spotify").
   - Leverages existing `SummaryMetricCollection` for operation result display.

**Backend calls**:
| Step | Endpoint | Use Case | Status |
|------|----------|----------|--------|
| 2 | `POST /playlists/{id}/links/{link_id}/sync` | `SyncPlaylistLinkUseCase` | ✅ Implemented (v0.4.4) |
| 3 | `GET /operations/{id}/progress` | SSE stream | ✅ Implemented (v0.3.1) |

**Edge cases**:
- A service that can't remove songs (Apple Music, v0.13.2+) has no **Push**, only **Pull**.
- Apple Music shows a playlist but not its songs: the pull stops and says so, and the Mixd playlist stays as it is.
- Sync conflicts (tracks modified on both sides since last sync): Backend resolves based on sync direction. Mixd Master = Mixd wins. Connector Master = connector wins. Summary shows conflict count.
- Connector API failure mid-sync: Partial sync committed. Summary shows "3 of 5 tracks synced. 2 failed." Retry option.

---

## 6. Workflows

> **Available starting v0.4.0** (persistence + visualization), **v0.4.1** (execution + run history), **v0.4.2** (run-first UX + run output), **v0.4.3** (visual editor + preview). Requires workflow persistence (`workflows` table), CRUD use cases, workflow API routes, and React Flow integration.

### 6.1 Workflow List

**Trigger**: User clicks **Workflows** in the sidebar.

**Steps**:

1. Workflow list page shows the user's own workflows. Every row is user-owned and editable — there is no template/custom distinction in the list (templates live in a separate gallery, see step 5).
   - Each row: Name, Description (truncated), Task Count, **Runs** (successful-run count, v0.10.1+), Node Type badges (colored category dots), Last Run status badge, Last Run date, Track count output (if last run succeeded), Actions
   - **Runs** counts *completed* runs only (`successful_run_count`) — failed/cancelled/crashed attempts are excluded, since Last Run already carries health. Zero renders as an em-dash, not "0".

2. **Status badges** (from last run, v0.4.1+):
   - **Never Run** (grey)
   - **Running** (blue, animated pulse)
   - **Completed** (green) with "42 tracks" output count
   - **Failed** (red) with error preview tooltip
   - **A live run outranks the last finished one** (v0.10.1+): while a run is in flight the row shows **Running**, whatever the previous run's status was.

3. **Action buttons** per row (identical for every workflow):
   - **Run** (v0.4.1+): Execute the workflow (with confirmation dialog)
   - **Inline Run status** (v0.4.2+): Per-row `[▶]` Run button. During execution: row shows "Running..." with spinner replacing Run button. On completion: last-run column live-updates via query invalidation. Each row uses its own `useWorkflowExecution(workflowId)` hook instance.
   - **Runs the tab didn't start are visible too** (v0.10.1+): the list subscribes to the app-global `active-runs` source (`useActiveRunWorkflowIds`), so a scheduler-triggered run — or one started in another tab or on another device — renders as Running here. Two independent constraints disable a Run button, and they are not the same thing: a workflow with a run already in flight has *its own* button disabled (the backend's active-run guard is per workflow); a workflow being streamed by *this* tab disables every *other* row, because the tab holds a single SSE slot.
   - **View**: Navigate to workflow detail
   - **Edit** (v0.4.3+): Open visual editor
   - **Duplicate** (v0.8.x): Copy into a new `"… (copy)"` workflow, then open it in the editor
   - **Delete** (danger, with confirmation)

4. **New Workflow** button in top-right opens an empty editor.

5. **From template** button (v0.8.x) opens the template gallery dialog: a list of built-in, file-backed pipelines. Selecting one instantiates a new editable user workflow server-side and opens it in the editor. With several services that can take a playlist, it first asks which one gets it; with one, it takes that; with none, the playlist stays in mixd.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Load list | `GET /workflows` | `ListWorkflowsUseCase` | ✅ Implemented (v0.4.0) |
| List templates | `GET /workflows/templates` | `list_workflow_defs()` | ✅ Implemented (v0.8.x) |
| Use template | `POST /workflows/templates/{id}/use` | `InstantiateWorkflowUseCase` | ✅ Implemented (v0.8.x) |
| Duplicate | `POST /workflows/{id}/duplicate` | `DuplicateWorkflowUseCase` | ✅ Implemented (v0.8.x) |

**Edge cases**:
- No user workflows yet: "No workflows yet. … Start from a template or build one from scratch." [From template] [New Workflow]
- No built-in templates available: gallery dialog shows an empty state.

---

### 6.2 Running a Workflow

**Trigger**: User clicks **Run** on a workflow in the list, or **Run** on the workflow detail page.

**Steps**:

1. **Pre-flight validation** (before confirmation dialog):
   - Backend checks required connectors: "Does this workflow need Spotify? Is it connected?"
   - If prerequisites unmet: Error toast: "This workflow requires Spotify. Connect it in Settings." with link to `/settings`.
   - If prerequisites met: Confirmation dialog opens.

2. Confirmation dialog:
   - "Run 'Weekly Obsessions'?"
   - Shows last run summary for context (if exists): "Last run: Mar 1, 42 tracks output"
   - **Run** / **Cancel**

3. User clicks **Run**.
   - Calls `POST /workflows/{id}/run`.
   - Returns `{ operation_id, run_id }`.

4. **Per-node live status visualization** (the "live pipeline" experience):
   - **From detail page (v0.4.2+)**: PipelineStrip animates inline — no page navigation on Run.
     - Each node dot transitions through states: **Pending** (grey) → **Running** (blue pulse + track count annotation) → **Completed** (green checkmark) → **Failed** (red X)
     - Progress bar below strip shows overall completion percentage
     - Current step description: "Running: Filter by metric (120 → 24 tracks)"
   - **From list page (v0.4.2+)**: Row shows "Running..." state, Run button becomes spinner. On completion, last-run column live-updates.
   - **From WorkflowRunDetail (historical inspection)**: Full React Flow DAG with per-node execution overlay (existing behavior from v0.4.1).
     - Each node in the DAG animates through states: **Pending** (grey, dashed border) → **Running** (blue, pulsing border) → **Completed** (green, solid border, track count badge) → **Failed** (red, solid border, error icon)
     - Current running node has a glow effect (using the `--shadow-glow` design token)
   - ~~Edges animate on completion: flowing particle animation shows data flow direction~~ *(deferred to v0.4.5 polish)*

5. SSE stream (`GET /operations/{id}/progress`) delivers two event types:
   - `progress` events (existing): overall operation progress
   - `node_status` events (new): per-node status updates
   ```
   event: node_status
   data: {"node_id": "filter_step", "node_type": "filter.by_metric", "status": "RUNNING", "input_track_count": 120}

   event: node_status
   data: {"node_id": "filter_step", "node_type": "filter.by_metric", "status": "COMPLETED", "output_track_count": 42, "duration_ms": 1200}
   ```

6. On completion:
   - All nodes green (or red for failures).
   - **Result summary**: "Pipeline complete. 42 tracks output to 'Weekly Obsessions - 2026-03-01' on Spotify."
   - Link to the output playlist (if destination created/updated one).
   - **Songs that didn't get there (v0.13.2+)** are named, in two lists: the ones that the service doesn't have, and the ones whose search got no answer, which the next run asks for again. A step that replaces or creates a playlist writes nothing while a search has no answer, and says so. `mixd workflow run` prints them, and the assistant reads them from the run.

7. **Inline completion (v0.4.2+)**:
   - **From detail page**: Last Run card updates with new run data. Summary card shows output track count + link to full run detail. Tanstack Query invalidation refreshes Recent Runs table.
   - **From list page**: Row's last-run column live-updates, the Runs count increments, and the Run button re-enables.

8. **Reconciliation fires on both edges of a run** (v0.10.1+): `afterRunStateChanged` (`web/src/lib/workflow-queries.ts`) invalidates the run list, workflow detail, workflow list, and `active-runs` when the run *starts* as well as when it reaches a terminal state — at terminal it also invalidates that specific run's detail query. Without the start edge, a freshly-started run only surfaced on other pages after the 25s idle poll, which reads as the click having done nothing.

**Backend calls**:
| Step | Endpoint | Use Case | Status |
|------|----------|----------|--------|
| 1 | `POST /workflows/{id}/run` | Pre-flight + execution | ✅ Implemented (v0.4.1) |
| 4-5 | `GET /operations/{id}/progress` | SSE with `node_status` events | ✅ Implemented (v0.4.1) |

**Edge cases**:
- **Apple Music as the destination (v0.13.2+)**: a run makes a new playlist, or adds the songs that an existing one doesn't have. It never removes, reorders or renames there, so the step asks for Append Mode, and the editor lists only playlists that take songs.
  - More new songs than the step may add (100, unless **Most new songs** says more): the step fails with `TOO_MANY_NEW_SONGS`, writes nothing, and says which setting to raise.
  - Apple Music doesn't show the new songs within a minute: the step fails, says how many are missing, and asks the user to look before they run it again. A second run would add what it can't see.
  - A request gets no answer: mixd doesn't send it again. The error says how many songs are there and how many may be, or that the new playlist may be there.
- Workflow already running: Backend returns `409 Conflict`. Toast: "This workflow is already running."
- A node fails mid-pipeline: Pipeline halts at failed node. Completed nodes keep their results. Error message shown on the failed node. Overall status: Failed.
- Connector not connected: Pre-flight check catches this before execution starts (see step 1).

---

### 6.3 Workflow Detail (Run-First Layout — v0.4.2)

**Trigger**: User clicks **View** on a workflow, or navigates to `/workflows/{id}`.

**Steps**:

1. Workflow detail page shows a **run-first layout** (v0.4.2 restructure — full DAG moved to editor and run inspection):
   - **Header**: Name, description, created/modified dates, `[Duplicate]` button (v0.8.x), `[Edit]` button → `/workflows/:id/edit` (v0.4.3), `[▶ Run]` button
   - **Pipeline Strip** (v0.4.2, replaces full DAG as the default view on this page — all DAG components are preserved for `WorkflowRunDetail` and the v0.4.3 editor):
     - Compact horizontal visualization — category-colored dots with human-readable labels connected by arrows, left-to-right
     - Labels derived from task config (e.g., `source.playlist` → playlist name, `filter.by_metric` → metric + threshold)
     - Branching workflows: show primary chain with `+N branches` indicator
     - Animates during inline execution: pending (grey) → running (blue pulse + track count) → completed (green checkmark) → failed (red X)
   - **Last Run Card** (v0.4.2):
     - Status badge, duration, track count, output playlist link
     - "⚠ Definition changed since this run" indicator when `run.definition_version < workflow.definition_version`
     - Standalone reusable component (designed for future scheduling UI integration)
   - **Recent Runs** table (v0.4.1):
     | Run | Started | Duration | Status | Output | Actions |
     |-----|---------|----------|--------|--------|---------|
     | #3 | Mar 1, 10:00 | 45s | Completed | 42 tracks | View |
     | #2 | Feb 22, 10:00 | 38s | Completed | 39 tracks | View |
     | #1 | Feb 15, 10:00 | 1m 12s | Failed | - | View |
     - "View" navigates to `WorkflowRunDetail` page (`/workflows/:id/runs/:runId`) which retains the full DAG

2. **Run Detail page** (`/workflows/:id/runs/:runId`) — the deep inspection view:
   - **Header**: Run # and workflow name, "Run Again" button (runs current definition, not snapshot), back link "← Hidden Gems" (workflow name)
   - "⚠ Definition changed since this run" indicator when `run.definition_version < workflow.definition_version`
   - **Live while the run is in flight** (v0.10.1+): if `active-runs` reports *this* run as active, the page adopts it from `WorkflowExecutionContext` and overlays live node statuses on the persisted records, so the DAG advances as the run executes. The status pill reads **Running** regardless of what the persisted row said at load. The guard is deliberately run-scoped — opening an *older* run while a newer one streams neither hijacks the SSE connection nor mislabels the run being viewed. Before v0.10.1 this page was a static snapshot that required a manual reload.
   - **Full DAG** re-renders from `definition_snapshot` (not current definition) with per-node execution overlay
   - Per-node execution overlay: input/output track counts, execution time, status color
   - **Per-node inspection** (click a node): side panel shows:
     - Track count delta: "Filter removed 78 of 120 tracks" or "Source loaded 120 tracks"
     - Execution time: "3.4s"
     - Sample output tracks: first 10 track titles with artist names
     - Error details for failed nodes (error message, stack trace preview)
   - **Run output display** (v0.4.2):
     - **Output tracks table** below the DAG: rank, title, artist, relevant metric values (e.g., play_count column if sorted by play count)
     - **Per-node details**: expand a node in the execution details list to see removed/kept tracks with reasons. E.g., "Filter by metric: removed 78 of 120 tracks" → expand → table of removed tracks with metric values
     - **Destination node details**: shows playlist diff — "Added 5 tracks, Removed 3 tracks" → expand → lists with per-track reasons ("not in source playlists", "filtered by play_count < 5")
   - **Execution timeline**: ~~horizontal bar chart showing duration per node (Temporal-inspired)~~ *(deferred to v0.4.5 polish)*
     - ~~Color-coded bars matching node category colors~~
     - ~~Total duration annotation~~

3. **Action buttons**: Run (v0.4.1), Duplicate (v0.8.x), Edit (v0.4.3), Delete

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Load workflow | `GET /workflows/{id}` | `GetWorkflowUseCase` | ✅ Implemented (v0.4.0) |
| Load history | `GET /workflows/{id}/runs` | `GetWorkflowRunsUseCase` | ✅ Implemented (v0.4.1) |
| Load run detail | `GET /workflows/{id}/runs/{run_id}` | `GetWorkflowRunsUseCase` | ✅ Implemented (v0.4.1) |

---

### 6.4 Creating/Editing a Workflow (Visual Editor -- v0.4.3)

> **DAG reuse**: The editor canvas reuses the existing v0.4.0 React Flow infrastructure — same 7 custom node components, `BaseWorkflowNode`, ELKjs layout, and `WorkflowCanvas` — upgraded from read-only to interactive mode (drag, connect, delete, undo/redo). This is not a rebuild.

**Trigger**: User clicks **New Workflow**, **Edit** on an existing workflow, or picks a template from the **From template** gallery (which instantiates the workflow server-side, then opens it here).

**Steps**:

1. Editor page opens with **three-panel layout**:
   - **Left: Node Palette** -- draggable node types organized by category
   - **Center: React Flow Canvas** -- interactive graph editor
   - **Right: Node Configuration Panel** -- form-based config for selected node
   - **Top: Editor Toolbar** -- Save, Preview, Run, Undo, Redo, Auto-Layout, Zoom to Fit, Delete Selected

2. **Building a workflow** (typical flow):
   a. User enters **Name** and **Description** in the header fields.
   b. User browses the **Node Palette** by category (Source, Enricher, Filter, Sorter, Selector, Combiner, Destination).
   c. User **drags** a node type from the palette onto the canvas. A new node appears at the drop position.
   d. User **connects** nodes by dragging from one node's output handle to another node's input handle. Edges appear showing data flow.
   e. User **clicks** a node to select it. The **Configuration Panel** appears on the right with the node's config form.
   f. User fills in config values (e.g., `metric_name: "lastfm_play_count"`, `min_value: 8`). Changes apply immediately.
   g. Repeat steps b-f for each node in the pipeline.
   h. User clicks **Auto-Layout** to clean up node arrangement (ELKjs layered algorithm).

3. **Node Palette** details:
   - Accordion sections by category: Source (3), Enricher (3), Filter (9), Sorter (8), Selector (2), Combiner (4), Destination (2)
   - Search/filter bar at top of palette
   - Each entry: category-colored icon, type name (e.g., "Filter by Metric"), brief description
   - Drag from palette to canvas with ghost preview at cursor
   - Data sourced from `GET /workflows/nodes` endpoint

4. **Node Configuration Panel** details:
   - Header: category badge, type name, description
   - Dynamic form fields generated from node's config schema:
     - Required fields marked with indicator
     - Text inputs, number inputs, select dropdowns, boolean toggles, date pickers
     - Inline validation (e.g., "metric_name is required", "min_value must be a number")
   - Changes update the Zustand store immediately (reflected on canvas node labels)

5. **Edge validation** (automatic):
   - Cannot connect a node to itself (self-loop prevention)
   - Cannot create duplicate edges between the same pair of nodes
   - Source nodes have no input handles, destination nodes have no output handles
   - Combiners accept multiple input edges
   - Cycle detection prevents circular dependencies

6. **Undo/Redo** (full history):
   - Every action (add node, remove node, connect edge, move node, config change) is recorded
   - Ctrl+Z to undo, Ctrl+Shift+Z to redo
   - Toolbar shows undo/redo buttons with disabled state when stack is empty

7. **Saving**:
   - User clicks **Save** (or Ctrl+S).
   - Editor serializes React Flow state (nodes + edges + config) -> `WorkflowDef` JSON.
   - Calls `POST /workflows` (new) or `PATCH /workflows/{id}` (edit).
   - Backend validates the definition (valid node types, valid DAG, required config fields).
   - On validation error: toast with error details, problematic nodes highlighted red on canvas.
   - Unsaved changes indicator: dot on Save button, browser `beforeunload` warning on navigation.

8. **Preview/Dry-run** (v0.4.3):
   - User clicks **Preview** in the toolbar.
   - Calls `POST /workflows/{id}/preview` (saved) or `POST /workflows/preview` (unsaved).
   - Backend executes the workflow but skips destination writes.
   - Preview panel slides in showing:
     - Output track count and first 20 track titles
     - Per-node summary: track count at each stage through the pipeline
     - "Preview mode -- no playlists were created or modified" banner
   - SSE progress shown during preview execution.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Load node types | `GET /workflows/nodes` | Node registry introspection | ✅ Implemented (v0.4.0) |
| Create | `POST /workflows` | `CreateWorkflowUseCase` | ✅ Implemented (v0.4.0) |
| Update | `PATCH /workflows/{id}` | `UpdateWorkflowUseCase` | ✅ Implemented (v0.4.0) |
| Validate | `POST /workflows/validate` | Validate definition | ✅ Implemented (v0.4.0) |
| Preview | `POST /workflows/{id}/preview` | `PreviewWorkflowUseCase` (dry-run) | ✅ Implemented (v0.4.3) |

**Edge cases**:
- Dropped node on invalid position (off canvas): Node snaps to nearest valid position.
- Edge to incompatible node type: Connection rejected silently (handle doesn't snap).
- Very large workflow (20+ nodes): Auto-layout keeps it organized. Minimap helps navigation.
- Workflow from template has nodes with service-specific config (e.g., Spotify playlist ID): User must update config values before saving. Validation catches unconfigured required fields.
- Browser refresh with unsaved changes: `beforeunload` warning prompts user to save or discard.

---

### 6.5 The AI Assistant (v0.9.0–v0.9.3)

> Shipped across v0.9.0 (chat shell + workflow generation), v0.9.0.1 (per-user opt-in BYO Anthropic key), v0.9.1 (full capability parity — every read/mutation as a confirmable tool), v0.9.2 (agentic depth — code-execution sandbox, research subagent, tool search, page-contextual routing), and v0.9.3 (MCP server). Primary persona varies by flow: the **Casual Enthusiast** gets a natural-language front door instead of the node catalog (6.5.1–6.5.3), the **Weekly Curator** delegates the Sunday ritual sentence by sentence (6.5.4–6.5.5), and the **Tinkerer** points external agents at the MCP surface (6.5.6).

The assistant is a persistent right-panel chat over a shared, parity-classified tool registry (34 tools: 14 read, 17 write — 5 of which launch background operations — and 3 agentic capabilities). Reads execute immediately; **every mutation is a two-phase proposal** the user must explicitly confirm. The same registry backs both the in-app chat and the v0.9.3 stdio MCP server.

#### 6.5.1 Enabling the Assistant (BYO Anthropic Key — v0.9.0.1)

**Trigger**: User wants the assistant. The entire chat surface (edge tab, Cmd/Ctrl+K binding, mobile "Ask" tab) is **hidden** until the user connects a key — no affordance is ever shown that would only error when used.

**Steps**:

1. User navigates to **Settings → Assistant** (`/settings/assistant`).
2. Not-connected state shows a 3-step guide: create a key in the Anthropic Console (external link), add billing first ("a key without billing is rejected on use"), paste the key (`sk-ant-…`) into a password-type input.
3. User clicks **Connect**. Button shows "Validating…":
   - Format is checked (`sk-ant-` prefix), then the key is **validated live** against the Anthropic API with a minimal completion — a key with no billing is caught here, not on first use.
   - On success: key is stored encrypted (write-only — never returned by any endpoint), toast "AI assistant connected", and the availability query invalidates so the chat surface (edge tab, keyboard shortcut, mobile tab) appears immediately without a reload.
4. Connected state shows a success card ("Your key is stored encrypted and never shown again") with **Test key** and **Remove** actions. A deployment-provided fallback shows "Using the server key" instead; adding a personal key overrides it.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Gate the chat surface | `GET /assistant/status` | `resolve_chat_source` → `{connected, source: "user"\|"server"}` | ✅ Implemented (v0.9.0.1) |
| Connect key | `PUT /assistant/key` | Live validation + encrypted store (token-store pattern, sanctioned v0.6.5 exception) | ✅ Implemented (v0.9.0.1) |
| Test key | `POST /assistant/key/test` | Probe stored (or supplied) key | ✅ Implemented (v0.9.0.1) |
| Remove key | `DELETE /assistant/key` | Delete stored key, evict adapter cache | ✅ Implemented (v0.9.0.1) |

**Edge cases**:
- Malformed key: inline error "That doesn't look like an Anthropic API key (expected 'sk-ant-…')" — no API call made.
- Valid-looking but rejected key (typo, no billing): `INVALID_API_KEY` surfaces inline on the form (not a toast) with guidance to check the copy and billing setup.
- No key and no server fallback: `POST /chat` returns `503 CHAT_UNAVAILABLE` — but the UI never offers chat in this state (fails closed while the status query loads or errors).
- Key connected in another tab: availability refetches on window focus, so the surface lights up without a reload.

#### 6.5.2 Chatting with the Assistant

**Trigger**: User opens the panel — clicks the slim edge tab on the right viewport edge (desktop), presses **Cmd/Ctrl+K** (toggles; inert until a key is connected), or taps the **Ask** tab in the mobile bottom nav (full-screen `/chat` route).

**Steps**:

1. Empty panel shows **suggested questions** ("Build me a Friday-night dinner playlist", "Find tracks I loved last year but haven't played recently", …) — clicking one sends it.
2. An **effort selector** (Quick / Standard / Thorough → low/high/xhigh reasoning effort) sits above the input; default Standard, persisted locally.
3. User types a message. `POST /chat` opens an SSE stream; the reply streams in as `token` events. Tool calls render live: `tool_start` (with a read/write `kind` so the UI never guesses), `tool_result`, and — for the v0.9.2 agentic capabilities — `code_start`/`code_result` (sandbox script + stdout) and a "Running deep analysis…" indicator for the research subagent. Stream ends with `done` or a typed `error` event.
4. **Page-contextual behavior** (v0.9.2): the client sends the coarse UI section (`dashboard`/`playlists`/`library`/`workflows`/`imports`) and, on `/workflows/:id/edit`, the open workflow's id. The server eagerly loads that section's tools (the rest stay behind BM25 tool search) and injects the open workflow plus per-user library stats into the system prompt.
5. Panel affordances: **Stop** aborts mid-stream, **Regenerate** re-runs the last turn, **New conversation** clears; Escape closes the panel (desktop).

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Send message | `POST /chat` (body: `messages`, `effort?`, `page?`, `current_workflow_id?`, `client_date?`; response: SSE) | `ChatUseCase` agentic loop over the tool registry | ✅ Implemented (v0.9.0) |

**Edge cases**:
- Rate limit: 20 requests per 60s sliding window per user, checked before the stream opens → `RATE_LIMIT_EXCEEDED` ("Too many chat requests. Please wait a moment and try again.").
- Client disconnect / Stop: chat SSE is ephemeral by design (no Last-Event-ID reconnect, unlike operation streams) — closing the stream cancels the server-side turn.
- Long thinking pauses: `: keepalive` SSE comments every 15s stop browsers/proxies from declaring the connection dead.
- Conversation caps: 50 messages (soft warning near the limit, then "This conversation is full"); 20 KB per message, 100 KB total per request.
- Mid-stream failures arrive as typed `error` events: `MAX_ROUNDS_EXCEEDED` (agentic loop hit its 24-turn budget), `RESPONSE_TRUNCATED`, `TOOL_EXECUTION_ERROR`, `ANTHROPIC_API_ERROR`, `CHAT_UNAVAILABLE`, `INTERNAL_ERROR`.
- Stale context: a deleted workflow id or failing stats query degrades to "no context" — it never 500s the chat.

#### 6.5.3 Asking for a Workflow

**Trigger**: User describes a playlist in plain language ("my top 20 most-played tracks from the last month that I've liked") — the flagship v0.9.0 story.

**Steps**:

1. The model calls `generate_workflow_def`; the result renders as a **workflow preview card**: name, description, node count, validation warnings, and the draft pipeline drawn with the **same read-only DAG renderer** (`WorkflowGraph`) used across the app.
2. Per the mutation rules the model proposes the matching `save_workflow` action in the same turn, so the card carries **Save workflow** / **Discard** buttons wired to that proposal.
3. **Iterate via chat**: "make it 30 tracks and exclude Christmas music" → a new draft card; older drafts collapse to "Replaced by a newer draft below" so refinement never leaves stale full-size graphs to scroll past.
4. User clicks **Save workflow** → confirms the pending proposal → the workflow persists; the card flips to "Saved" with an **Open in workflows** link. From there the user can refine in the visual editor (6.4).
5. A **feedback row** ("Was this draft helpful?") records explicit thumbs up/down; thumbs-down opens an optional note field first.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Generate + save | `POST /chat` (tools: `generate_workflow_def`, `save_workflow`; save confirmed via the `confirmation` payload, see 6.5.4) | Draft validated against the node registry; save runs `CreateWorkflowUseCase`/`UpdateWorkflowUseCase` | ✅ Implemented (v0.9.0) |
| Draft feedback | `POST /chat/feedback` | `RecordChatFeedbackUseCase` (prompt + generated def + signal + note) | ✅ Implemented (v0.9.0) |

**Edge cases**:
- Model skipped the save proposal: **Save** sends "Save this workflow." as a chat message, which proposes it. An expired proposal says so on its card and asks the user to ask again.
- Generated draft has issues (unknown metric, unconfigured field): warnings listed on the card before the user decides to save.
- Editing context: on `/workflows/:id/edit` the open workflow rides the request, so "add a filter to this" updates the current workflow (proposal mode "Save changes") instead of creating a new one.

#### 6.5.4 The Assistant Performs a Write (Two-Phase Confirmation)

**Trigger**: User asks for any mutation — "tag those tracks `context:revival`", "remove duplicates from my Loved playlist", "delete that workflow". Full mutation coverage (every write a human can perform in the UI or CLI) shipped in v0.9.1.

**Steps**:

1. The model calls a `kind: "write"` tool. It **never executes**: the tool's propose path stores a `PendingAction` server-side and streams back a `pending_confirmation` payload.
2. The panel renders a **confirmation card**: a plain-language description plus a standard `changes` list (before/after lines) — detailed enough to decide without leaving chat, so approval is a real decision, never a rubber stamp. An optional `warning` banner renders **before** the Confirm button; `severity: "destructive"` escalates the card to red alert styling.
3. User clicks **Confirm** (or **Cancel**). The decision goes back as the `confirmation` payload on the next `POST /chat`; the server claims the pending action (owner-checked), executes the same use case the human UI calls, and the model narrates the outcome in the new stream. Cancel discards the action and the model acknowledges.
4. **Attribution**: assistant-launched background operations are recorded with `initiated_by: "assistant"` and show an **Assistant badge** on the Activity page (`/settings/activity`) — agent activity is auditable in the same UI a human uses, without trusting one's memory of the chat.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Propose (in-stream) | `POST /chat` → `tool_result` with `status: "pending_confirmation"` | Write dispatcher propose path → `pending_action_store` | ✅ Implemented (v0.9.0, all writes v0.9.1) |
| Confirm / cancel | `POST /chat` (body: `confirmation: {action_id, approved}`) | `execute_confirmed_action` — same use case as the human route | ✅ Implemented (v0.9.0) |

**Edge cases**:
- Confirmation expiry: pending actions live **5 minutes**; confirming later returns `ACTION_EXPIRED` ("This action has expired. Please try again.") — the model re-proposes on request.
- Ownership: claiming another user's action id is `FORBIDDEN`; actions are single-use (claimed or cancelled, never replayed).
- Cancel is idempotent — cancelling an already-expired action is a no-op.
- Batch mutations via the v0.9.2 sandbox: a script can *compute* a batch change, but write tools are never sandbox-callable — the commit still surfaces as one visible confirmation card with the full change list.

#### 6.5.5 Long-Running Operation from Chat

**Trigger**: User asks for something that takes minutes — "import my Last.fm history", "sync my Friday playlist", "run Weekly Obsessions" (`run_workflow`, `run_sync`, `import_connector_playlists`, `sync_playlist_link` and others).

**Steps**:

1. The tool proposes like any write (6.5.4). On confirm, the server launches the **same background operation machinery** the REST routes use and returns `{status: "operation_started", operation_id, run_id, description}`.
2. The panel renders a live **operation progress card** (same `OperationProgress` bar as the settings pages) that subscribes to the operation's SSE stream — no chat-specific progress channel. The card appears *before* the model's narration streams in.
3. Terminal states (complete/failed/cancelled) render in place; when the backend recorded a persistent run, an **Open run** link deep-links to the activity row (`/settings/activity?run=<id>`).
4. The run log row carries the Assistant attribution badge (6.5.4 step 4).

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Confirm → launch | `POST /chat` (confirmation) → synthetic `tool_result` with `operation_started` | Interface-layer launcher maps the claimed action to the same launchers the REST routes use | ✅ Implemented (v0.9.1) |
| Live progress | `GET /operations/{id}/progress` | Existing per-operation SSE (Last-Event-ID reconnect) | ✅ Implemented (v0.3.1, reused) |

**Edge cases**:
- Closing the chat panel doesn't kill the operation — it runs in the background machinery; progress is recoverable from the run log and the operation stream supports reconnect.
- Failures surface in the card's terminal state and in the run log with the usual retry affordances (4.x flows).
- Workflow runs launched from chat appear in the workflow's Recent Runs (6.3) like any other run; per-run attribution lives in the operation-run log, not the workflow run history (the `workflow_runs` log has no assistant badge).

#### 6.5.6 Using Mixd from an External MCP Client (v0.9.3)

**Trigger**: A Tinkerer wants Claude Desktop, Cursor, or Claude Code to read from and act on their mixd library — the registry as a tool surface for agents that bring their own loop.

**Steps**:

1. User runs `mixd mcp install` (options: `--client claude-desktop|cursor|claude-code`, `--print` for raw JSON). It prints the `mcpServers` config snippet — `{"command": "mixd", "args": ["mcp", "serve"]}` — plus per-client guidance on where the config lives (for Claude Code, the `claude mcp add` command instead).
2. User merges the snippet and restarts the client. The client launches `mixd mcp serve` as an stdio subprocess; identity resolves from the environment like every CLI command (`MIXD_USER_ID` env → `DEFAULT_USER_ID`), with the install snippet pinning `MIXD_USER_ID` for non-default users.
3. The client lists **the same registry tools** the in-app assistant uses — reads and synchronous writes, listed in the [capability matrix](capability-matrix.md), annotated from `kind` (`readOnlyHint`, `destructiveHint`). The 3 agentic capabilities are not exposed (the client brings its own loop); `steer_playback` isn't either, because it acts without a confirmation; the 5 long-running operation tools are gated on the MCP Tasks extension.
4. **In-band two-phase confirmation**: a write tool called without `confirm: true` returns a structured preview + `confirm_token` instead of executing — the same pending-action store and preview renderer as chat. The client (or its human) reviews, then calls again with `confirm: true` and the token; the same use case the web UI calls commits.

**Backend calls** *(stdio JSON-RPC, not REST — no web endpoints involved)*:
| Action | Method / Command | Use Case | Status |
|--------|------------------|----------|--------|
| Register with a client | `mixd mcp install` (CLI) | Pure config-snippet generation | ✅ Implemented (v0.9.3) |
| Serve | `mixd mcp serve` (stdio) → `tools/list`, `tools/call` | Shared tool registry, second consumer | ✅ Implemented (v0.9.3) |
| Confirm a write | `tools/call` with `confirm: true` + `confirm_token` | `pending_action_store.claim` → `execute_confirmed_action` | ✅ Implemented (v0.9.3) |

**Edge cases**:
- Expired or unknown `confirm_token`: the server transparently **re-proposes** (fresh preview, new token) — never a stale commit.
- **Argument drift**: if the confirm call's arguments differ from what was previewed, the call is rejected (the token is consumed; the client must re-preview) — a client can never believe it confirmed B while A commits.
- Malformed token (not a UUID): treated as a fresh preview, not an error.
- Long-running tools (`run_workflow`, imports, syncs) are **not yet exposed** over MCP — deferred to the gated Tasks-extension epic; asking an MCP client to run a workflow fails tool discovery rather than blocking indefinitely.
- stdout carries the JSON-RPC protocol; all logging routes to stderr so it never corrupts the stream.

---

## 7. Dashboard & Data Quality

> **Dashboard available starting v0.3.3.** Requires stats aggregation use cases. Unmatched tracks review (7.2) requires `GetUnmappedTracksUseCase` from v0.7.0.

### 7.1 Dashboard Overview

**Trigger**: User navigates to `/` (home page / dashboard).

**Steps**:

1. Dashboard shows **stat cards** at the top:
   - Total Tracks in the library (Flow 2.1), with breakdown by connector
   - Total Plays (all time)
   - Rated Tracks (with a count for each rating)
   - Playlists (canonical count)
   - Workflows (count, last run status)

2. **Connector Health** section:
   - Status per connector: Connected/Disconnected, Last API call status, Token expiry
   - Connectors needing attention (expired token, disconnected) link to Settings

3. **Data Freshness** alerts:
   - "Spotify liked songs last synced 14 days ago" (links to Import Center)
   - "Last.fm play history up to date"
   - Staleness thresholds configurable in settings

4. **Recent Activity** feed:
   - Last 10 operations with status and timestamp
   - Click to see details

**Backend calls**:
| Section | Endpoint | Use Case | Status |
|---------|----------|----------|--------|
| Stats | `GET /stats/dashboard` | `GetDashboardStatsUseCase` | ✅ Implemented (v0.3.3) |
| Connector health | `GET /connectors` | Connector status | ✅ Implemented (v0.3.0) |
| Freshness | `GET /imports/checkpoints` | Checkpoint query | ✅ Implemented (v0.3.1) |

---

### 7.2 Reviewing Unmatched Tracks

**Trigger**: Dashboard shows "47 tracks without Spotify mappings" or user navigates to a data quality view.

**Steps**:

1. **Unmatched tracks view** (could be a filter on the library, or a dedicated section):
   - Table: Track title, Artist, Source (where this track came from), Missing connectors
   - Sorted by: most recently imported first

2. For each unmatched track, user can:
   - **Search and Map**: Opens the mapping correction flow (Flow 2.3) for the relevant connector
   - **Dismiss**: Mark as "intentionally unmapped" (some tracks legitimately don't exist on all services)
   - **Bulk Resolve**: Select multiple tracks and trigger batch enrichment/matching

3. **Batch resolve** for unmatched tracks:
   - Select tracks → "Re-match Selected"
   - Calls enrichment/matching use case for the selected tracks
   - Progress view shows matching progress
   - Summary: "15 of 47 tracks matched. 32 remain unmatched."

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| List unmatched | `GET /tracks?unmapped_for=spotify&limit=50` | `GetUnmappedTracksUseCase` | Needs implementation (v0.7.0) |
| Batch re-match | `POST /tracks/rematch` | `MatchAndIdentifyTracksUseCase` | Needs implementation (use case exists; no REST endpoint) |

**Edge cases**:
- Track genuinely doesn't exist on a service (regional restrictions, removed catalog): Dismissed tracks don't appear in future unmatched lists.
- Very many unmatched tracks (>1,000): Paginate. Suggest batch resolve rather than individual mapping.

---

## 8. Artists & Albums

> **Artists shipped in v0.12.1, albums (8.3, 8.4) in v0.12.2.** Backlog: [v0.12.x](../backlog/v0.12.x.md).

### 8.1 Browsing Artists

**Trigger**: User clicks "Artists" in the sidebar navigation.

**Steps**:

1. `/artists` list page renders: name, track count, play count, favorite status (heart), connectors. The most-played artist is first by default.
2. User can search by artist name, sort by plays, name, track count or latest favorite, and show all, the favorites, or the ones with the same name: artists that share a name with another one, while neither the user nor MusicBrainz said if they are the same act.
3. Clicking a row navigates to the artist detail page (8.2).

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| List/search artists | `GET /api/v1/artists` | `ListArtistsUseCase` | ✅ Implemented (v0.12.1) |

**Edge cases**:
- Empty library (no artists yet): empty state pointing at Import Center.
- An artist is listed with one library song (Flow 2.1), or as a favorite. Track counts are of library songs.
- Artists that share a name are separate rows, and a line under the name tells them apart: MusicBrainz's description, or a song that credits the artist. Artists that are one act can be shown as one (flow 8.2).
- Nothing left to decide under "Same name": an empty state says so and leads back to all artists.

### 8.2 Artist Detail & Favoriting

**Trigger**: User clicks an artist row, or an artist name on a track detail page.

**Steps**:

1. `/artists/:id` shows artist info, track and play counts, connector links (Spotify/Last.fm profile URLs), and all library tracks by the artist (existing track table, pre-filtered).
2. Heart toggle in the header favorites/unfavorites the artist; state reflects immediately.
3. The Albums section shows the six newest albums credited to the artist, each linked to flow 8.4. With more than six, "View all N albums" opens flow 8.3 filtered to the artist.
4. "Other artists named X" lists the artists that share the name, each with what tells it apart. "Same artist" shows both as one, with the songs, albums, plays and services of both. "Different artists" is remembered, and not asked again. The user can also leave it open.
5. "Includes N other artists" lists the ones that are shown as part of this one, and who said so: the user, or MusicBrainz, when it lists the services' pages under one artist. "Separate" shows one on its own again.
6. Each answer in steps 4 and 5 offers an Undo, which brings back what was shown before.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Detail | `GET /api/v1/artists/{id}` | `GetArtistDetailUseCase` | ✅ Implemented (v0.12.1) |
| Favorite | `POST /api/v1/artists/{id}/favorite` | `FavoriteArtistUseCase` | ✅ Implemented (v0.12.1) |
| Unfavorite | `DELETE /api/v1/artists/{id}/favorite` | `FavoriteArtistUseCase` | ✅ Implemented (v0.12.1) |
| Same artist, different artists, separate | `PUT /api/v1/artists/{id}/answers/{other_id}` | `AnswerSameArtistUseCase` | ✅ Implemented (v0.12.2.7) |
| Undo an answer | `PUT /api/v1/artists/answers` | `UndoSameArtistAnswerUseCase` | ✅ Implemented (v0.12.2.7) |
| Tracks by artist | `GET /api/v1/tracks?artist_id=` | `ListTracksUseCase` | ✅ Implemented (v0.12.1) |
| Albums by artist | `GET /api/v1/albums?artist_id=` | `ListAlbumsUseCase` | ✅ Implemented (v0.12.2) |

**Edge cases**:
- Artist with no library song: the Tracks section shows the ones outside it, with the line "Not in your library: you haven't played, liked, rated, tagged or saved them."
- Kind or MusicBrainz id not known yet: opening the page or the list looks them up and fills them in, without a reload. Until then, and when MusicBrainz does not know the artist, the field is left out.
- Artist with no connector mappings (backfilled from JSON only): sections render, connector links absent.
- Favorite/unfavorite is idempotent — double-click doesn't error.
- The address of an artist that is part of another one shows that one. A favorite on either counts for both.
- Steps 4 and 5 show only when there is an artist to list.

### 8.3 Browsing Albums

**Trigger**: User clicks "Albums" under Library in the sidebar, or in the More sheet on a phone.

**Steps**:

1. `/albums` list page renders: cover, title, artist(s), type, release year, track count, play count. The most-played album is first by default. Search by album or artist (`/` focuses the box), sort by plays, title, release date (newest first only) or track count, and paginate. All of it lives in the URL.
2. Optional filter by artist (`?artist=`, deep-linked from 8.2). A chip names the artist and clears the filter.
3. Clicking a row opens the album page (8.4), whose back link returns to the same list.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| List/search albums | `GET /api/v1/albums` | `ListAlbumsUseCase` | ✅ Implemented (v0.12.2) |

**Edge cases**:
- An album is listed with one library song (Flow 2.1). Track counts are of library songs.
- An album can lack its cover, type and year. The list looks up the ones on the page and fills them in, without a reload. A column with nothing to show has an em-dash, sortable nulls-last. On phone cards, what is not known is left out.
- Only the release year shows: the API does not say whether a date is exact.
- An album credited to no artist shows "Various Artists".

### 8.4 Album Detail

**Trigger**: User clicks an album row, or an album name in the Library, on a track or artist page, or in a playlist; or "Go to album" in a track's row menu.

**Steps**:

1. `/albums/:id` shows the album header (cover art when a connector mapping provides one, title, artist), its type, release year and MusicBrainz link, how many of its tracks are in the library and how long they last, those tracks in disc and track order, and each service's edition with its own title.
2. Track rows are the Library's: preference, tags, add to playlist, bulk selection and Undo work the same way.
3. After v0.13.5: "You own this" with the pressing's details. After v0.13.6: "Log a listen" button (flow 9.3) and "Recent listens".

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Detail + tracks | `GET /api/v1/albums/{id}` | `GetAlbumDetailUseCase` | ✅ Implemented (v0.12.2) |

**Edge cases**:
- Only library songs are listed, with no word of the others. An album that has none of them opens by link and shows the others, with the line "Not in your library: you haven't played, liked, rated, tagged or saved them."
- No cover art available from any connector, or one that does not load: placeholder art, no broken image.
- Multi-disc albums: track listing grouped by disc, then "Other tracks" for those with no number.
- No service states track numbers: no number column; tracks are in title order.
- Cover, track order, type or year not known yet: opening the page looks them up and fills them in, without a reload. Until then, and when no service knows it, the field is left out.
- No connector mappings: the section says so.
- The album was joined to another one: its old address shows the album that stayed.
- Two editions of one album: each has a page of its own until both have been looked up, which opening or listing them does. A shared barcode, or MusicBrainz and the name, then joins them.

---

## 9. Collection & Physical Listens

> Connecting Discogs is implemented (v0.11.1). The rest is 🔜 Planned: the collection in [v0.13.5](../backlog/v0.13.x.md#v0135-the-record-collection), manual listens in [v0.13.6](../backlog/v0.13.x.md#v0136-manual-listens).

### 9.1 Importing a Discogs Collection

**Trigger**: User connects Discogs in Settings with their own personal access token, or runs the "Discogs collection" card in Settings → Sync.

**Steps**:

1. User pastes the token; mixd checks it live and stores it encrypted.
2. The import runs like any other sync, with live progress and a line in Activity.
3. Summary: "N records, M on albums you already had, K new albums".
4. Later imports add new records and mark the ones that left the collection.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Save token | `PUT /connectors/discogs/token` | Token storage | ✅ Implemented (v0.11.1) |
| Import collection | `POST /sync/targets/discogs:collection/run` | Collection import | 🔜 Planned (v0.13.5) |

**Edge cases**:
- Token refused: the card says "Reconnect".
- Discogs allows 60 requests a minute: the import slows down and goes on.
- The listing breaks off: nothing is marked as gone.
- A record whose album mixd doesn't know: the album is added, without adding a song to the library.

### 9.2 Browsing the Collection

**Trigger**: User clicks "Collection" in the sidebar.

**Steps**:

1. `/collection` lists the owned records with format, year, country, label and catalogue number. Sort by artist, title or date added; filter by format.
2. A record opens its album page (8.4), which says "You own this".
3. Discogs data is credited with a link to its page there. If it is older than 6 hours, opening the page refreshes it.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| List collection | `GET /api/v1/collection` | `ListCollectionUseCase` | 🔜 Planned (v0.13.5) |

**Edge cases**:
- Records that left the collection are hidden unless the user asks for them.
- Two copies of one pressing are two records.

### 9.3 Logging a Manual Listen

**Trigger**: User finishes a record, opens the album page, clicks "Log a listen".

**Steps**:

1. The form asks when the record ended (default: now) or when it started, in local time.
2. It shows each song of the record with its time, also songs that aren't in mixd yet, before anything is written.
3. "Also send to Last.fm" is on if Last.fm is connected.
4. Saving stores the plays. The confirmation gives the number of songs and has Undo.
5. "Recent listens" on the album page lists logged listens, each with Undo.

**Backend calls**:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Preview | `POST /api/v1/albums/{id}/listens/preview` | Same calculation, no write | 🔜 Planned (v0.13.6) |
| Log listen | `POST /api/v1/albums/{id}/listens` | `RecordAlbumListenUseCase` | 🔜 Planned (v0.13.6) |
| Take back | `DELETE /api/v1/albums/{id}/listens/{listen_id}` | Marks the plays as withdrawn | 🔜 Planned (v0.13.6) |

**Edge cases**:
- A song without a known length counts as a play and isn't sent to Last.fm; the preview says so.
- Last.fm refuses a song or is down: the plays are stored, the reason is shown per song, and what can be sent later is sent by the next run.
- The scrobble comes back with a later Last.fm import: it joins the existing play, and no count grows.
- Taken back after it was sent: the scrobble stays on Last.fm, and the user is told.

---

## Cross-Cutting Concerns

### Operation Cancellation

All long-running operations (imports, workflow runs, syncs) support cancellation:

1. **Cancel button** visible during any active operation.
2. Calls `POST /operations/{id}/cancel`.
3. Backend sets operation status to `CANCELLED`.
4. SSE stream delivers final event with `status: "CANCELLED"`.
5. Progress view shows: "Operation cancelled. Partial results preserved."

Backend calls:
| Action | Endpoint | Use Case | Status |
|--------|----------|----------|--------|
| Cancel | `POST /operations/{id}/cancel` | Cancel operation | Needs implementation |

### Persistent Operation Awareness

Active operations are visible globally:
- **Sidebar indicator**: Small badge/dot on "Imports" nav item when operations are running.
- **Background operations toast**: When user navigates away from a progress view, a persistent toast shows "Import running... 45%" with a link to return.
- **Tab title**: "Mixd (Importing...)" while an operation is active.

### Error Handling Patterns

All API errors follow a consistent format:
```json
{
  "error": {
    "code": "PLAYLIST_NOT_FOUND",
    "message": "Playlist with ID 42 not found",
    "details": { "playlist_id": 42 }
  }
}
```

HTTP status codes:
- `400` -- Invalid request (bad input, validation failure)
- `404` -- Resource not found
- `409` -- Conflict (operation already running, duplicate link)
- `422` -- Validation error (invalid workflow definition, bad JSON)
- `429` -- Rate limited (forwarded from connector APIs)
- `500` -- Internal server error
- `503` -- Service unavailable (connector not connected)

### Result Summaries

Import and sync operations return structured result summaries leveraging the existing `SummaryMetricCollection` system:
- Track counts: imported, skipped (duplicate), failed, total
- Timing: duration, API calls made
- Service-specific details: rate limit encounters, retry counts

These summaries are displayed consistently across all operation completion views.
