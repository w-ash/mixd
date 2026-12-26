# Likes Sync Guide

mixd brings in the songs that you like on one service, and likes them on another.

## Before you start

Connect both services: `mixd connectors` shows their state.

## Bring likes in, and send them on

```bash
mixd sync run spotify:likes          # Spotify's liked songs into your library
mixd sync run lastfm:likes_export    # love on Last.fm what you like in mixd
mixd sync run apple:likes            # your Apple Music favorites into your library
mixd sync run apple:likes_export     # a heart on Apple Music for what you like in mixd
```

Run them again at any time. An import from Spotify reads back to the last run that read everything, one from Apple Music reads the whole list each time, and an export sends only what is not there yet.

| Option | On | What it does |
|---|---|---|
| `--limit 100` | both | Stops after 100 songs, for example for a first try. An import finishes its page: 50 songs on Spotify, 100 on Apple Music |
| `--force` | the import | Reads the whole list again |

Every sync also has a card in the web app under Settings → Sync, where you can put it on a schedule. From the shell: `mixd sync schedule spotify:likes --daily --at 03:30`.

`mixd sync run` and `mixd sync schedule` list the valid targets when they get an unknown one.

## Apple Music

- **Each like that mixd sends also adds the song to your Apple Music library.** Apple does that by itself. mixd can't take the song out again, so you remove it in the app, by hand. Every way to start or schedule this export says so first, with the number of likes that wait. The web app asks how many to send now, and offers 100. `mixd sync run` asks unless you give `--limit 5` or `--yes`, and `mixd sync schedule` asks unless you give `--yes`.
- A song that Apple says you dislike is left alone. It counts as one that can't be sent. Whether "Suggest Less" in the app makes Apple say that was not tried.
- To stop an export that runs, disconnect Apple Music. It ends after the 25 songs that it is sending.
- mixd looks a song up by its ISRC, the recording's own code. A song that Apple Music doesn't have is looked for again later, less often each time, and the result counts it as one that can't be sent.
- Apple Music doesn't say when you liked a song, so a like gets the time of the import that brings it.
- mixd reads the playlist "Favorite Songs". If it can't tell which of your playlists that is, the import stops and says so.
- A song in your library without a heart is not a like.

## Good to know

- `--limit` counts the likes that got there, and those that got no answer, because they can be there. The next run finds those.
- A scheduled export stops by itself after ten minutes, and the next one goes on. The run says how many likes still wait.
- Likes are only added. When you take one back on one service, it stays on the others and in mixd.
- A like that you take back on a service that mixd sends likes to isn't sent there again: mixd remembers that it was there once.
- A like that you take back on a service that mixd only reads likes from, such as Spotify, goes when a workflow checks your likes there: the song leaves the liked songs of that service, and gets no rating for that like. A rating that it has already stays.
- The card of an export says how many likes it will send, before you start it.
- Last.fm finds a song by artist and title. The run says how many songs Last.fm refused, and the next export tries them again. A song without an artist's name is not sent, and doesn't count as a like to send.

## Related Documentation

- **[CLI Reference](cli.md)** - Complete CLI command reference
- **[Architecture: Layers & Patterns](../architecture/layers-and-patterns.md)** - Connector capabilities and use cases
