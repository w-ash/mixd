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

Probe date: 2026-12-26, 16 well-known records (`scripts/probe_apple.py albums`). It answers without the MUT header.

- [At most 100 ids](https://developer.apple.com/documentation/applemusicapi/get-multiple-catalog-albums). 25 albums took 0.3 seconds and 266 KB, 100 took 2.3 seconds and 970 KB. mixd sends 25, because each album [brings up to 300 songs](https://developer.apple.com/documentation/applemusicapi/albums/relationships-data.dictionary); `relationships.tracks.next` leads to the rest.
- [Attributes](https://developer.apple.com/documentation/applemusicapi/albums/attributes-data.dictionary): `upc` is the barcode. `isSingle` means that the album has one song, so a single with two songs has it false; its title ends in " - Single". No flag names an EP; its title ends in " - EP". A best-of by one artist and a sampler both have `isCompilation`. mixd reads the title's ending first.
- `artwork.url` has `{w}` and `{h}`, and `artwork.width` is the largest size.
- `upc` was there each time, with 12 to 14 digits, some with zeros in front. Whether it equals the one that Spotify states: not found.
- An id that Apple doesn't have is left out of the answer, and the others come.
- `artists` names the parts of "A & B" as two artists. A sampler by "Various Artists" has none.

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
- A playlist without songs answers 404 here (2026-12-26, see Playlists).

### GET /v1/me/ratings/songs?ids=

- Documented: [1 likes, -1 dislikes](https://developer.apple.com/documentation/applemusicapi/get-multiple-personal-content-ratings-6wab5). A rating without a `value` is none. Inference: a song without a rating is left out. No limit of ids is documented; mixd sends 25.
- How a "Suggest Less" of the app reads: not tried. Inference: -1.
- A 404 for several ids doesn't say which one it means, so mixd asks about each alone. Inference: a 404 for one id means that the song has no rating.
- Whether two ids of one recording share a rating: not found.

### PUT /v1/me/ratings/songs/{id}

- Body: `{"type": "rating", "attributes": {"value": 1}}`. Answers 200. Apple's reference names the type `ratings` in one place, and its example has `rating`.
- **It also adds the song to the user's library** when mixd sets the heart. Not every song that got its heart in the app is in the library (2026-12-26). The API documents no call that removes a song from the library.

### DELETE /v1/me/ratings/songs/{id}

- Answers 204. Within 12 seconds the song is out of the favorites playlist, `inFavorites` is false and the rating is gone.
- The copy that the heart put into the library stays.
- It deletes a dislike as well. So mixd reads the rating first, and sends the `DELETE` only for an id that has a 1. A check sees a heart that was taken back.

### What the sign-in can do

- One MUT reads the playlist and the ratings, and writes a rating. It is the one that reads the plays, so nobody has to sign in again for hearts.

## Playlists

Probe date: 2026-12-26, one account, one playlist (`scripts/probe_apple.py playlists`). `playlists.py` builds on this.

- [Create](https://developer.apple.com/documentation/applemusicapi/create-a-new-library-playlist) answers 201 with the playlist. Two seconds later it is in the list and can be read by its id, with `canEdit` true.
- **An empty playlist answers 404 (`40403`) for its songs**, though it can be read by its id. mixd reads a 404 as empty only for a playlist that it just created, and for an append if it has stored no songs of it. Any other 404 means "not known", so that a pull never empties a copy (`_has_no_songs`).
- [Add](https://developer.apple.com/documentation/applemusicapi/add-tracks-to-a-library-playlist) answers 204 without a body. It worked two seconds after the create. If the first add answers 404 all the same, mixd waits until the playlist can be read, and sends it again.
- The songs showed within 4 seconds each time, at the end and in the order sent, under the catalog ids that were sent. Apple [documents](https://developer.apple.com/documentation/applemusicapi/add-tracks-to-a-library-playlist) that a delay is possible, so mixd waits up to 60 seconds (`_LOOK_AGAIN_AFTER`).
- Repeats stay, inside one request and across two.
- **A song that the country's catalog doesn't have is left out without a word.** The answer is 204 and the other songs of the request are added. mixd asks the catalog for each id before it writes.
- One request took 100 songs. Whether it takes more: not tried. mixd sends 100 (`_SONGS_PER_REQUEST`).
- `lastModifiedDate` moves with each add. `meta.total` counts the entries.
- An added song was not in the user's library, five minutes and an hour later. The Music app has a setting for that; whether it applies here: not found.
- There is [no call](https://developer.apple.com/documentation/applemusicapi/playlists-api) to remove, reorder or rename.
- Documented: a library playlist has a cover and a description, and no number of songs.
- **A link that others can open needs a `pl.u-` id** (2026-12-27). A create with `isPublic: true` answers with it, as `playParams.globalId`, and `https://music.apple.com/{storefront}/playlist/{globalId}` opens the playlist, also signed out. It shows the owner's name. Apple's example has `isPublic`, its list of fields doesn't.
- A playlist that was created without `isPublic` has no `globalId`, and its `catalog` relationship is empty. Reported, not tried: it gets one when the user copies its link in the Music app, and `PATCH` refuses `isPublic`.
- **A link to a song names the country**: `https://music.apple.com/{storefront}/song/{id}`, because each country has its own ids. Search engines list song pages at `/us/song/{name}/{id}` and `/gb/song/{name}/{id}`. That it opens without the name, as artists and albums do: not tried. [Reported](https://community.metabrainz.org/t/itunes-geo-references/103166), not tried: without the country, an id that only one country has leads to "not found". mixd leaves the country out only while it doesn't know it.
- `https://music.apple.com/{storefront}/library/playlist/p.…` is an address of Apple's web player. Signed out it goes to the home page without a word. `music://` addresses with a `p.` id fail in the Mac's Music app.

## Error envelope

- Errors arrive as JSON:API: `{"errors": [{id, title, detail, status, code}]}`.
- `status` and `code` are strings.
- `code` observed values: `"40300"` (bad MUT), `"40005"` (invalid parameter value).
