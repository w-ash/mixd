# Likes Sync Guide

A like on a service rates the song in mixd, and your rating likes the song on the services. mixd has no like of its own.

## Before you start

Connect both services: `mixd connectors` shows their state.

## How ratings and likes follow each other

| What happens | Result |
|---|---|
| You like a song on Spotify or Apple Music | It gets at least the rating that a like means there. That replaces Hmm and no rating, and never lowers one |
| You rate a song high enough | The next export likes it on the service |
| You rate a song Nah or Skip by hand | The next export takes the like back on every service. Until then, a rating that is high enough for a service cancels that there. So does a lower one, if the song was rated too low for that service before the Nah or Skip |
| You lower a rating by hand in another way, and it is too low for a service then | The next export takes the like back there. Until then, a higher rating cancels that |
| You rate a song Nah or Skip, and mixd finds an older like of it | The rating stands, and the like is taken back |
| You like a song again after that | It counts as a new like. On Apple Music, which gives no dates, mixd sees that only if an import ran in between |

**You choose for each service what a like there means, Yah or Star.** It holds in both directions: a new like gives at least that rating, and mixd likes your songs from that rating up. Until you change it, it is Yah for Spotify and Apple Music, and Star for Last.fm. A new choice changes no rating and takes no like back.

Nothing but a rating that you change by hand takes a like back: no new setting, no playlist, no merge of two songs. A song that was rated too low for a service already keeps its like too, unless you rate it Nah or Skip.

Only the rating before and the one at the end count, not the steps between them. A Yah that becomes a Nah and then a Hmm before the next export loses its like, as it does when it goes straight to Hmm.

## Bring likes in, and send them on

```bash
mixd sync run spotify:likes          # Spotify's liked songs into your library
mixd sync run spotify:likes_export   # like on Spotify what you rated Yah or Star
mixd sync run lastfm:likes_export    # love on Last.fm what you rated Star
mixd sync run apple:likes            # your Apple Music favorites into your library
mixd sync run apple:likes_export     # a heart on Apple Music for what you rated Yah or Star
```

Run them again at any time. An import from Spotify reads back to the last run that read everything, one from Apple Music reads the whole list each time, and an export sends only what is not there yet. It takes back first.

| Option | On | What it does |
|---|---|---|
| `--limit 100` | both | Stops after 100 songs, for example for a first try. An import finishes its page: 50 songs on Spotify, 100 on Apple Music |
| `--limit 0` | the export | Sends nothing, and only takes likes back |
| `--force` | the import | Reads the whole list again |

Every sync also has a card in the web app under Settings → Sync, where you can put it on a schedule. From the shell: `mixd sync schedule spotify:likes --daily --at 03:30`.

`mixd sync run` and `mixd sync schedule` list the valid targets when they get an unknown one.

## Spotify

- The export needs a permission that older sign-ins don't have. Connect Spotify again to give it. Everything else goes on without it.
- A song that you saved on Spotify already is left alone and keeps its date.

## Apple Music

- **Each like that mixd sends also adds the song to your Apple Music library.** Apple does that by itself. The song stays there when mixd takes the like back, so you remove it in the app, by hand. Every way to start or schedule this export says so first, with the number of likes that wait. The web app asks how many to send now, and offers 100. `mixd sync run` asks unless you give `--limit 5` or `--yes`, and `mixd sync schedule` asks unless you give `--yes`.
- A song that Apple says you dislike is left alone, and keeps that also when mixd takes likes back. It counts as one that can't be sent. Whether "Suggest Less" in the app makes Apple say that was not tried.
- To stop an export that runs, disconnect Apple Music. It ends after the 25 songs that it is sending.
- mixd looks a song up by its ISRC, the recording's own code. A song that Apple Music doesn't have is looked for again later, less often each time, and the result counts it as one that can't be sent.
- Apple Music doesn't say when you liked a song, so a like gets the time of the import that brings it. If you rated the song Nah or Skip and mixd can't tell which came first, both stay as they are.
- mixd reads the playlist "Favorite Songs". If it can't tell which of your playlists that is, the import stops and says so.
- A song in your library without a heart is not a like.

## Good to know

- `--limit` counts the likes that got there, and those that got no answer, because they can be there. The next run finds those. It doesn't count or hold back what is taken back.
- A scheduled export stops by itself after ten minutes, and the next one goes on. The run says how many likes still wait.
- A like that you take back on a service yourself changes nothing in mixd and on the other services.
- mixd never likes that song there again, also after a workflow checked your likes: it remembers that the like was there once.
- A like that fails to go stays marked, and the next export tries again.
- The card of an export says how many likes it sends and how many it takes back, before you start it. `mixd sync run` says so too, and asks before it takes one back.
- Last.fm finds a song by artist and title. The run says how many songs Last.fm refused, and the next export tries them again. A song without an artist's name is not sent, and doesn't count as a like to send.

## Related Documentation

- **[CLI Reference](cli.md)** - Complete CLI command reference
- **[Architecture: Layers & Patterns](../architecture/layers-and-patterns.md)** - Connector capabilities and use cases
