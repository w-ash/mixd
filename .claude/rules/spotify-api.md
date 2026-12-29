---
paths:
  - "src/infrastructure/connectors/spotify/**"
---
# Spotify Web API Rules

- Take endpoints and field names from the [OpenAPI spec](https://developer.spotify.com/reference/web-api/open-api-schema.yaml). Several were renamed: `/playlists/{id}/items`, not `/tracks`; `/me/library`, not the endpoints per type.
- Add no OAuth scope before a feature needs it.
- Read a user's collection to its last page (`next` or `total`). The largest `limit` differs per endpoint.
- **A sign-in ends 180 days after the user gave it** (`SIGN_IN_LIFETIME`), and a refresh doesn't extend that: `extra_data["authorized_at"]` is the anchor. It shows only as a 400 `invalid_grant` on the refresh. Never retry that one.
