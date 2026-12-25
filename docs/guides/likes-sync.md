# Likes Sync Guide

mixd brings in the songs that you like on one service, and likes them on another.

## Before you start

Connect both services: `mixd connectors` shows their state.

## Bring likes in, and send them on

```bash
mixd sync run spotify:likes          # Spotify's liked songs into your library
mixd sync run lastfm:likes_export    # love on Last.fm what you like in mixd
```

Run both again at any time. The import reads back to the last run that read everything, and the export sends only what is not there yet.

| Option | On | What it does |
|---|---|---|
| `--limit 100` | both | Stops after 100 songs, for example for a first try. The import finishes its page of 50 |
| `--force` | the import | Reads the whole list again |

Every sync also has a card in the web app under Settings → Sync, where you can put it on a schedule. From the shell: `mixd sync schedule spotify:likes --daily --at 03:30`.

`mixd sync run` and `mixd sync schedule` list the valid targets when they get an unknown one.

## Good to know

- Likes are only added. Taking one back doesn't travel, and a like that you take back at a service isn't sent there again.
- The card of an export says how many likes it will send, before you start it.
- Last.fm finds a song by artist and title. The run says how many songs Last.fm refused, and the next export tries them again. A song without an artist's name is not sent, and doesn't count as a like to send.

## Related Documentation

- **[CLI Reference](cli.md)** - Complete CLI command reference
- **[Architecture: Layers & Patterns](../architecture/layers-and-patterns.md)** - Connector capabilities and use cases
