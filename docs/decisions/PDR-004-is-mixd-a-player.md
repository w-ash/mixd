# PDR-004: Is Mixd a Player?

**Status**: Open — leaning: no, mixd steers and records what other apps play (2026-12-25, unconfirmed by owner)

**Question**: Does mixd ever produce sound itself, or does it only show, steer and record what the user's own apps play?

**Why it matters / blast radius**: The first plan for Now Playing held an in-tab Apple Music player, because Apple gives a website no other way to know what a user hears. That makes mixd the place where people listen: playback controls, queues, audio that must survive navigation, content protection that needs HTTPS, and a second source of plays. It was the largest story of its cycle, and it was filed as a feature. Not playing keeps mixd a tool beside the user's own apps, and leaves Apple Music out of Now Playing.

**Decide-by trigger**: (a) the user asks for Apple Music in Now Playing after v0.13.3 has shipped for Spotify, or (b) another feature needs sound, such as listening through a workflow's result before saving it.

**Do-nothing default**: Now Playing works for Spotify by remote control. Apple Music plays keep arriving through the recently-played feed.

## Dimensions

| Dimension | Steers only | Plays too |
|---|---|---|
| Apple Music in Now Playing | Not possible | The only way |
| Where the user listens | Their own app, any device | A browser tab that must stay open |
| Plays in the ledger | From the services' feeds | mixd has to record its own unless Apple's feed returns them, which the v0.13.0 probe can show |
| Work | One capability per service | A player, its surface, and its failure states |

## Evidence ledger

| Date | Type | Source | What it shows | Supports | Strength/caveat |
|---|---|---|---|---|---|
| 2026-12-25 | [A] | Apple developer forum, [thread 841024](https://developer.apple.com/forums/thread/841024), [thread 845320](https://developer.apple.com/forums/thread/845320) | Users miss plays from the library and own playlists in the recently-played feed. Whether plays from MusicKit JS appear there: not found | Plays too, only if mixd records them itself | User reports without an answer from Apple |

## What would change my mind

- **Toward playing**: the probe shows that Apple's feed misses much of what the user hears, so that mixd's own player would be the only exact witness.
- **Toward never**: Now Playing for Spotify is used little after a few months.

## Scale ladder

The answer doesn't depend on the number of users, except that Spotify allows an app the owner and five others.

## History

- 2026-12-25 — Opened while the v0.13 plan was rebuilt. The Apple player moved out of Now Playing to [unscheduled](../backlog/unscheduled.md#additional-connector-support). The token endpoint, the MusicKit loader and the sign-in exist since v0.11.0, so little is lost by waiting.
