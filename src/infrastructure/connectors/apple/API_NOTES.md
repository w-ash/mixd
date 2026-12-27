# Apple Music API Notes

Facts verified against the live API. Probe date: 2026-08-22. Storefront: `us`. A line that says "documented" was read in Apple's reference and not tried. "Inference" marks what follows from the facts and nobody tried.

## Authentication errors: 401 vs 403

- A bad developer token causes HTTP 401.
- So does a token with an `origin` claim on a request without that `Origin` header (2026-12-26). Apple's cache can hide this: a public song that others asked for too answers 200 (`x-cache: TCP_HIT` or `TCP_MEM_HIT`). Test with a request that is not cached.
- A bad or dead Music User Token (MUT) causes HTTP 403.
- The 403 body does not contain a `TOKEN_EXPIRED` string.
- Rule: 401 = instance problem (developer token). 403 on a MUT-bearing endpoint = user problem (reauthorize).
- The client treats a 403 as a MUT rejection and sets `reauth_required`. It counts only if `GET /v1/me/storefront` answers 403 too.
- How a 403 for one song or playlist differs from one for a dead MUT: not found. Apple's [status codes](https://developer.apple.com/documentation/applemusicapi/http-status-codes) name only the token, and privacy settings of the account.
- A 401 never sets `reauth_required`.

Verbatim 403 body for a dead MUT:

```json
{"errors": [{"code": "40300", "detail": "Invalid authentication",
  "id": "REDACTED", "status": "403", "title": "Forbidden"}]}
```

## GET /v1/me/storefront

- Requires the MUT header.
- Returns one storefront resource. `id` (for example `"us"`) and `supportedLanguageTags` are consumed.

## GET /v1/catalog/{storefront}/songs?filter[isrc]=

- A hit returns 200 with matching songs in `data`.
- One ISRC can return many songs. Observed: 43 songs for one ISRC (one recording, many releases).
- Correlate results by `attributes.isrc`, not by position.
- A miss returns 200 with empty `data`. A miss is not an error.
- `meta.filters.isrc` maps each requested code to its matching song references.
- Catalog songs carry `isrc` and `durationInMillis` reliably.
- Catalog `playParams` is `{id, kind}` only. No `catalogId`.
- All observed song ids are numeric strings.

Redacted miss sample:

```json
{"data": [], "meta": {"filters": {"isrc": {"QQQAA0000001": []}}}}
```

## GET /v1/catalog/{storefront}/songs?ids=

- Returns full song resources for known ids.
- Same song shape as the ISRC lookup. Same `playParams` rule.
- Documented: [at most 300 ids](https://developer.apple.com/documentation/applemusicapi/get-multiple-catalog-songs-by-id).
- Documented: a song links its artists [by id only](https://developer.apple.com/documentation/applemusicapi/songs/relationships-data.dictionary). `include=artists` adds their names. mixd needs those, because `artistName` is one name for the whole credit ("A & B").
- With the MUT header and `extend=inFavorites` each song says whether the user likes it (2026-12-26).

## GET /v1/catalog/{storefront}/albums?ids=

Documented, not tried.

- [At most 100 ids](https://developer.apple.com/documentation/applemusicapi/get-multiple-catalog-albums). mixd sends 25, because each album [brings up to 300 songs](https://developer.apple.com/documentation/applemusicapi/albums/relationships-data.dictionary); `relationships.tracks.next` leads to the rest.
- [Attributes](https://developer.apple.com/documentation/applemusicapi/albums/attributes-data.dictionary): `upc` is the barcode. `isSingle` means that the album has one song. No flag names an EP; its title ends in " - EP".
- `artwork.url` has `{w}` and `{h}`, and `artwork.width` is the largest size.
- Not found: whether `upc` is always there, and whether it equals the one that Spotify states.

## GET /v1/catalog/{storefront}/songs?filter[equivalents]=

- Returns the storefront-local equivalent for each requested id.
- `meta.filters.equivalents` maps each requested id to its equivalent references.
- A same-storefront id maps to itself.

## GET /v1/me/recent/played/tracks

- Requires the MUT header.
- Maximum `limit` is 30. `limit=50` returns 400 with code `"40005"`.
- Paging is offset-based. `next` looks like `/v1/me/recent/played/tracks?offset=30&types=songs`.
- The window is at least 60 items deep (two full pages observed, `next` still present).
- The window contains unique songs only. Apple collapses repeats.
- A re-listen MOVES an item to the head. It does not prepend a duplicate.
- Consequence: the importer's conflict-skip turnover path is the designed handling. The honest floor is a ~30-song fingerprint that ages out.
- Items report no timestamps and no play durations.
- `playParams` is `{id, kind}` only, as in the catalog. `playParams.catalogId` comes with library songs only.

Verbatim over-limit error body:

```json
{"errors": [{"code": "40005", "detail": "Value must be an integer less than or
  equal to 30, but was: 50", "id": "REDACTED",
  "source": {"parameter": "limit"}, "status": "400",
  "title": "Invalid Parameter Value"}]}
```

## Hearts

Probe date: 2026-12-26, one account, two songs. `hearts.py` builds on this.

**A heart in the app is a rating of 1.** A song that got its heart in the app reads 1 from `GET /v1/me/ratings/songs`. A song that got 1 through the API is in the favorites playlist, with `inFavorites` true, 12 seconds later.

### GET /v1/me/library/playlists

- The favorites playlist is named "Favorite Songs" and has `canEdit`, `hasCatalog` and `isPublic` false.
- No attribute marks it as the favorites playlist: not found. mixd goes by the name, `canEdit` and `hasCatalog`.
- [Documented](https://developer.apple.com/documentation/applemusicapi/get-all-library-playlists): the name is localized, and `l` sets the language. It takes a value of the storefront's `supportedLanguageTags`.
- Inference: `l` with an English tag gives the English name of this playlist too, and British English spells it "Favourite Songs".
- Inference: an account that never hearted a song has no such playlist.
- The page size of this list is not documented, so mixd sends no `limit`.

### GET /v1/me/library/playlists/{id}/tracks

- Entries are `library-songs`. `playParams.catalogId` names the catalog song. They carry no ISRC and no date, also with `extend=dateAdded`.
- `meta.total` counts the entries.
- Documented: [at most 100 for each page](https://developer.apple.com/documentation/applemusicapi/fetch-a-relationship-on-this-resource-by-name-5l22w).
- The newest heart came first both times. Nothing documents the order, so mixd reads to the end.
- Inference: a 404 on the first page of a playlist that was just listed means that it has no songs.

### GET /v1/me/ratings/songs?ids=

- Documented: [1 likes, -1 dislikes](https://developer.apple.com/documentation/applemusicapi/get-multiple-personal-content-ratings-6wab5). A rating without a `value` is none. Inference: a song without a rating is left out. No limit of ids is documented; mixd sends 25.
- How a "Suggest Less" of the app reads: not tried. Inference: -1.
- A 404 for several ids doesn't say which one it means, so mixd asks about each alone. Inference: a 404 for one id means that the song has no rating.
- Whether two ids of one recording share a rating: not found.

### PUT /v1/me/ratings/songs/{id}

- Body: `{"type": "rating", "attributes": {"value": 1}}`. Answers 200. Apple's reference names the type `ratings` in one place, and its example has `rating`.
- **It also adds the song to the user's library.** The API documents no call that removes a song from the library.

### DELETE /v1/me/ratings/songs/{id}

- Answers 204. Within 12 seconds the song is out of the favorites playlist, `inFavorites` is false and the rating is gone.
- The copy that the heart put into the library stays.
- mixd sends no `DELETE`. A check sees a heart that was taken back.

### What the sign-in can do

- One MUT reads the playlist and the ratings, and writes a rating. It is the one that reads the plays, so nobody has to sign in again for hearts.

## Playlists

Nothing here was tried yet: `scripts/probe_apple.py playlists` asks. `playlists.py` builds on it.

- Documented: [create](https://developer.apple.com/documentation/applemusicapi/create-a-new-library-playlist) answers 201 with the playlist. [Add](https://developer.apple.com/documentation/applemusicapi/add-tracks-to-a-library-playlist) puts songs at the end and answers 204 without a body. There is [no call](https://developer.apple.com/documentation/applemusicapi/playlists-api) to remove, reorder or rename.
- Documented: a new resource can show late in the library. How late: not found. mixd waits up to 60 seconds (`_LOOK_AGAIN_AFTER`).
- How many songs one request takes: not found. mixd sends 25 (`_SONGS_PER_REQUEST`).
- Inference: a playlist that was just created answers 404 for its songs. On any other playlist mixd takes a 404 as "not known", so that a pull never empties a copy (`_has_no_songs`). An append takes it as empty, unless mixd has stored songs of it.
- Whether a new playlist takes songs at once: not found. If the first add answers 404, mixd waits until the playlist can be read, and sends it again.
- Whether Apple keeps two equal songs: not found. mixd waits until each different song shows once.
- What Apple does with an id that has left the catalog: not found. mixd asks the catalog for each id before it writes.
- Documented: a library playlist has a cover and a description, and no number of songs.
- An address that opens a library playlist: not found. mixd accepts `https://music.apple.com/library/playlist/p.…`, from memory.
- Whether adding a song also puts it into the library: not found. If so, `connector.py` says it in `capability_notes`.

## Error envelope

- Errors arrive as JSON:API: `{"errors": [{id, title, detail, status, code}]}`.
- `status` and `code` are strings.
- `code` observed values: `"40300"` (bad MUT), `"40005"` (invalid parameter value).
